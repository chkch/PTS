package main

import (
	"bytes"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestIssueRunnerCertificate(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Second)
	fixture := newFixture(t, now)
	first := readIssuance(t, fixture.run(t, "7", now))
	second := readIssuance(t, fixture.run(t, "7", now))

	if first.SerialNumber.Cmp(second.SerialNumber) == 0 {
		t.Fatal("renewal reused the first serial number")
	}
	if first.Subject.CommonName != "node-1" || len(first.DNSNames) != 0 ||
		first.IsCA || first.KeyUsage != x509.KeyUsageDigitalSignature ||
		len(first.ExtKeyUsage) != 1 || first.ExtKeyUsage[0] != x509.ExtKeyUsageClientAuth {
		t.Fatalf("unexpected certificate identity or usage: %+v", first)
	}
	if !first.NotBefore.Equal(now) || !first.NotAfter.Equal(now.Add(7*24*time.Hour)) ||
		!first.PublicKey.(*ecdsa.PublicKey).Equal(&fixture.runnerKey.PublicKey) {
		t.Fatal("issued certificate has the wrong validity or public key")
	}
	roots := x509.NewCertPool()
	roots.AppendCertsFromPEM(fixture.caPEM)
	verify := x509.VerifyOptions{
		Roots: roots, CurrentTime: now, KeyUsages: []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth},
	}
	if _, err := first.Verify(verify); err != nil {
		t.Fatalf("issued client certificate failed verification: %v", err)
	}
	verify.KeyUsages = []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}
	if _, err := first.Verify(verify); err == nil {
		t.Fatal("client certificate was accepted for server authentication")
	}
}

func TestRejectInvalidIssuance(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Second)
	tests := []struct {
		name    string
		days    string
		at      time.Time
		alter   func(*testing.T, *issueFixture)
		wantErr string
	}{
		{"zero validity", "0", now, nil, "valid-days"},
		{"validity above cap", "31", now, nil, "valid-days"},
		{"validity beyond CA", "11", now, nil, "validity"},
		{"CA expired", "1", now.Add(11 * 24 * time.Hour), nil, "validity"},
		{"CA not yet valid", "1", now.Add(-2 * time.Hour), nil, "validity"},
		{"missing CA usage", "1", now, func(t *testing.T, f *issueFixture) {
			f.writeCA(t, x509.KeyUsageDigitalSignature)
		}, "signing CA"},
		{"mismatched CA key", "1", now, func(t *testing.T, f *issueFixture) {
			writeKey(t, f.key, f.runnerKey)
		}, "CA key pair"},
		{"invalid CSR signature", "1", now, func(t *testing.T, f *issueFixture) {
			f.writeCSR(t, f.runnerKey, true)
		}, "CSR signature"},
		{"CA key in CSR", "1", now, func(t *testing.T, f *issueFixture) {
			f.writeCSR(t, f.caKey, false)
		}, "CA public key"},
		{"invalid node", "1", now, func(_ *testing.T, f *issueFixture) {
			f.node = "node with space"
		}, "node"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			f := newFixture(t, now)
			if tc.alter != nil {
				tc.alter(t, f)
			}
			var stdout bytes.Buffer
			err := run(f.args(tc.days), &stdout, tc.at)
			if err == nil || !strings.Contains(err.Error(), tc.wantErr) || stdout.Len() != 0 {
				t.Fatalf("expected %q and no issuance, got %v and %q", tc.wantErr, err, stdout.String())
			}
		})
	}
}

type issueFixture struct {
	cert, key, csr, node string
	now                  time.Time
	caKey, runnerKey     *ecdsa.PrivateKey
	caPEM                []byte
}

func newFixture(t *testing.T, now time.Time) *issueFixture {
	t.Helper()
	dir := t.TempDir()
	f := &issueFixture{
		cert: filepath.Join(dir, "ca.pem"), key: filepath.Join(dir, "ca.key"),
		csr: filepath.Join(dir, "runner.csr"), node: "node-1",
		now: now, caKey: newKey(t), runnerKey: newKey(t),
	}
	f.writeCA(t, x509.KeyUsageCertSign)
	writeKey(t, f.key, f.caKey)
	f.writeCSR(t, f.runnerKey, false)
	return f
}

func (f *issueFixture) writeCA(t *testing.T, usage x509.KeyUsage) {
	t.Helper()
	template := &x509.Certificate{
		Subject:   pkix.Name{CommonName: "Runner CA"},
		NotBefore: f.now.Add(-time.Hour), NotAfter: f.now.Add(10 * 24 * time.Hour),
		IsCA: true, BasicConstraintsValid: true, KeyUsage: usage,
	}
	der, err := x509.CreateCertificate(rand.Reader, template, template, &f.caKey.PublicKey, f.caKey)
	if err != nil {
		t.Fatal(err)
	}
	f.caPEM = writePEM(t, f.cert, "CERTIFICATE", der)
}

func (f *issueFixture) writeCSR(t *testing.T, key *ecdsa.PrivateKey, tamper bool) {
	t.Helper()
	der, err := x509.CreateCertificateRequest(rand.Reader, &x509.CertificateRequest{
		Subject: pkix.Name{CommonName: "caller-claimed-node"}, DNSNames: []string{"gateway.example"},
	}, key)
	if err != nil {
		t.Fatal(err)
	}
	if tamper {
		der[len(der)-1] ^= 1
	}
	writePEM(t, f.csr, "CERTIFICATE REQUEST", der)
}

func (f *issueFixture) args(days string) []string {
	return []string{
		"--ca-cert", f.cert, "--ca-key", f.key, "--csr", f.csr, "--node", f.node, "--valid-days", days,
	}
}

func (f *issueFixture) run(t *testing.T, days string, now time.Time) []byte {
	t.Helper()
	var output bytes.Buffer
	if err := run(f.args(days), &output, now); err != nil {
		t.Fatal(err)
	}
	return output.Bytes()
}

func newKey(t *testing.T) *ecdsa.PrivateKey {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	return key
}

func writeKey(t *testing.T, filename string, key *ecdsa.PrivateKey) {
	t.Helper()
	der, err := x509.MarshalPKCS8PrivateKey(key)
	if err != nil {
		t.Fatal(err)
	}
	writePEM(t, filename, "PRIVATE KEY", der)
}

func writePEM(t *testing.T, filename, kind string, der []byte) []byte {
	t.Helper()
	data := pem.EncodeToMemory(&pem.Block{Type: kind, Bytes: der})
	if err := os.WriteFile(filename, data, 0600); err != nil {
		t.Fatal(err)
	}
	return data
}

func readIssuance(t *testing.T, payload []byte) *x509.Certificate {
	t.Helper()
	var issuance struct {
		CertificatePEM   string            `json:"certificate_pem"`
		CertificateNodes map[string]string `json:"certificate_nodes"`
	}
	if err := json.Unmarshal(payload, &issuance); err != nil {
		t.Fatal(err)
	}
	block, _ := pem.Decode([]byte(issuance.CertificatePEM))
	if block == nil || block.Type != "CERTIFICATE" {
		t.Fatal("issuance has no PEM certificate")
	}
	fingerprint := sha256.Sum256(block.Bytes)
	if len(issuance.CertificateNodes) != 1 ||
		issuance.CertificateNodes[hex.EncodeToString(fingerprint[:])] != "node-1" {
		t.Fatal("issuance did not produce the Gateway binding")
	}
	cert, err := x509.ParseCertificate(block.Bytes)
	if err != nil {
		t.Fatal(err)
	}
	return cert
}
