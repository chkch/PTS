// runner-issue signs an approved Runner CSR with a dedicated deployment CA.
package main

import (
	"bytes"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"
)

func main() {
	if err := run(os.Args[1:], os.Stdout, time.Now()); err != nil && !errors.Is(err, flag.ErrHelp) {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func run(args []string, output io.Writer, now time.Time) error {
	flags := flag.NewFlagSet("runner-issue", flag.ContinueOnError)
	caCert := flags.String("ca-cert", "", "dedicated self-signed Runner CA certificate (PEM)")
	caKey := flags.String("ca-key", "", "Runner CA private key (unencrypted PEM)")
	csrPath := flags.String("csr", "", "approved Runner certificate request (PEM)")
	node := flags.String("node", "", "pre-provisioned Runner node ID")
	days := flags.Int("valid-days", 7, "certificate validity in days (1–30)")
	if err := flags.Parse(args); err != nil {
		return err
	}
	if flags.NArg() != 0 || *caCert == "" || *caKey == "" || *csrPath == "" {
		return errors.New("specify --ca-cert, --ca-key and --csr without positional arguments")
	}
	if *node == "" || !utf8.ValidString(*node) || utf8.RuneCountInString(*node) > 128 ||
		strings.ContainsFunc(*node, func(r rune) bool { return unicode.IsSpace(r) || unicode.IsControl(r) }) {
		return errors.New("--node must contain 1–128 characters without whitespace or control characters")
	}
	if *days < 1 || *days > 30 {
		return errors.New("--valid-days must be between 1 and 30")
	}

	pair, err := tls.LoadX509KeyPair(*caCert, *caKey)
	if err != nil {
		return fmt.Errorf("load CA key pair: %w", err)
	}
	if len(pair.Certificate) != 1 {
		return errors.New("expected one self-signed Runner signing CA")
	}
	ca, err := x509.ParseCertificate(pair.Certificate[0])
	if err != nil {
		return fmt.Errorf("parse Runner CA: %w", err)
	}
	if !ca.BasicConstraintsValid || !ca.IsCA ||
		ca.KeyUsage&x509.KeyUsageCertSign == 0 || !bytes.Equal(ca.RawSubject, ca.RawIssuer) ||
		ca.CheckSignatureFrom(ca) != nil {
		return errors.New("expected one self-signed Runner signing CA")
	}

	now = now.UTC().Truncate(time.Second)
	expires := now.Add(time.Duration(*days) * 24 * time.Hour)
	if now.Before(ca.NotBefore) || expires.After(ca.NotAfter) {
		return errors.New("requested certificate validity falls outside CA validity")
	}

	csrPEM, err := os.ReadFile(*csrPath)
	if err != nil {
		return fmt.Errorf("read CSR: %w", err)
	}
	block, rest := pem.Decode(bytes.TrimSpace(csrPEM))
	if block == nil || block.Type != "CERTIFICATE REQUEST" || len(bytes.TrimSpace(rest)) != 0 {
		return errors.New("expected one PEM certificate request")
	}
	csr, err := x509.ParseCertificateRequest(block.Bytes)
	if err != nil {
		return fmt.Errorf("parse CSR: %w", err)
	}
	if err := csr.CheckSignature(); err != nil {
		return fmt.Errorf("verify CSR signature: %w", err)
	}
	if bytes.Equal(csr.RawSubjectPublicKeyInfo, ca.RawSubjectPublicKeyInfo) {
		return errors.New("CSR must use a different key from the CA public key")
	}

	template := &x509.Certificate{
		Subject:               pkix.Name{CommonName: *node},
		NotBefore:             now,
		NotAfter:              expires,
		BasicConstraintsValid: true,
		KeyUsage:              x509.KeyUsageDigitalSignature,
		ExtKeyUsage:           []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth},
	}
	der, err := x509.CreateCertificate(rand.Reader, template, ca, csr.PublicKey, pair.PrivateKey)
	if err != nil {
		return fmt.Errorf("sign Runner certificate: %w", err)
	}
	issued, err := x509.ParseCertificate(der)
	if err != nil {
		return fmt.Errorf("parse issued certificate: %w", err)
	}
	roots := x509.NewCertPool()
	roots.AddCert(ca)
	if _, err := issued.Verify(x509.VerifyOptions{
		Roots: roots, CurrentTime: now, KeyUsages: []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth},
	}); err != nil {
		return fmt.Errorf("verify issued Runner certificate: %w", err)
	}

	fingerprint := sha256.Sum256(der)
	return json.NewEncoder(output).Encode(struct {
		CertificatePEM   string            `json:"certificate_pem"`
		CertificateNodes map[string]string `json:"certificate_nodes"`
	}{
		CertificatePEM:   string(pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})),
		CertificateNodes: map[string]string{hex.EncodeToString(fingerprint[:]): *node},
	})
}
