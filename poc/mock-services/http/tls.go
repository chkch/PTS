package mockhttp

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"math/big"
	"net"
	"sync"
	"sync/atomic"
	"time"
)

// TlsCounts is the ground truth of TLS on the Mock: the connections whose handshake
// completed, and the requests served over each negotiated protocol version. A plaintext
// Mock leaves both empty.
type TlsCounts struct {
	// BusinessRequests excludes admin traffic. A stats call cannot prove that the
	// workload itself used TLS.
	BusinessRequests int            `json:"business_requests"`
	Handshakes       int            `json:"handshakes"`
	Requests         map[string]int `json:"requests"`
}

// fixtureTLS is a throwaway certificate authority and a certificate for 127.0.0.1 that it
// signed, made afresh for every start of the Mock. The client verifies the certificate
// against the authority, which the Mock hands out on standard output. Both keys are
// P-256: the system verifier of macOS refused an ed25519 certificate as a broken key size.
type fixtureTLS struct {
	config     *tls.Config
	caPEM      []byte
	handshakes atomic.Int64
}

func newFixtureTLS() (*fixtureTLS, error) {
	authorityKey, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, err
	}
	now := time.Now()
	authority := &x509.Certificate{
		SerialNumber:          big.NewInt(1),
		Subject:               pkix.Name{CommonName: "PTS Fixture CA"},
		NotBefore:             now.Add(-time.Hour),
		NotAfter:              now.Add(24 * time.Hour),
		IsCA:                  true,
		BasicConstraintsValid: true,
		KeyUsage:              x509.KeyUsageCertSign | x509.KeyUsageDigitalSignature,
	}
	authorityDER, err := x509.CreateCertificate(rand.Reader, authority, authority, authorityKey.Public(), authorityKey)
	if err != nil {
		return nil, err
	}
	authorityCert, err := x509.ParseCertificate(authorityDER)
	if err != nil {
		return nil, err
	}
	leafKey, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, err
	}
	leaf := &x509.Certificate{
		SerialNumber: big.NewInt(2),
		Subject:      pkix.Name{CommonName: "127.0.0.1"},
		IPAddresses:  []net.IP{net.ParseIP("127.0.0.1")},
		NotBefore:    now.Add(-time.Hour),
		NotAfter:     now.Add(24 * time.Hour),
		KeyUsage:     x509.KeyUsageDigitalSignature,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
	}
	leafDER, err := x509.CreateCertificate(rand.Reader, leaf, authorityCert, leafKey.Public(), authorityKey)
	if err != nil {
		return nil, err
	}
	fixture := &fixtureTLS{caPEM: pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: authorityDER})}
	fixture.config = &tls.Config{
		Certificates: []tls.Certificate{{Certificate: [][]byte{leafDER}, PrivateKey: leafKey}},
		MinVersion:   tls.VersionTLS12,
	}
	return fixture, nil
}

// countingListener wraps every accepted connection in TLS and counts the connections
// whose handshake completed, whether or not they go on to carry a request.
type countingListener struct {
	net.Listener
	config     *tls.Config
	handshakes *atomic.Int64
}

func (l *countingListener) Accept() (net.Conn, error) {
	conn, err := l.Listener.Accept()
	if err != nil {
		return nil, err
	}
	return &countedConn{Conn: tls.Server(conn, l.config), handshakes: l.handshakes}, nil
}

// countedConn is the server's view of a TLS connection: it answers ConnectionState and
// HandshakeContext as tls.Conn does, so the http.Server treats it as one, and counts the
// handshake once it completed.
type countedConn struct {
	net.Conn
	handshakes *atomic.Int64
	once       sync.Once
}

func (c *countedConn) ConnectionState() tls.ConnectionState {
	return c.Conn.(*tls.Conn).ConnectionState()
}

// HandshakeContext runs the handshake for a server that starts it itself, as Go's does.
func (c *countedConn) HandshakeContext(ctx context.Context) error {
	err := c.Conn.(*tls.Conn).HandshakeContext(ctx)
	c.count()
	return err
}

func (c *countedConn) Read(p []byte) (int, error) {
	n, err := c.Conn.Read(p)
	c.count()
	return n, err
}

func (c *countedConn) count() {
	c.once.Do(func() {
		if c.ConnectionState().HandshakeComplete {
			c.handshakes.Add(1)
		}
	})
}
