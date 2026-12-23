package nativeexecutor

import (
	"context"
	"errors"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"strconv"
	"strings"
	"time"
)

// TargetClient sends a single request per connection under a trusted origin and endpoint policy.
type TargetClient struct {
	scheme         string
	host           string
	port           uint16
	allowed        map[netip.AddrPort]struct{}
	lookup         func(context.Context, string, string) ([]netip.Addr, error)
	authorize      func(context.Context) error
	resolveSecrets func(context.Context, []runtimeSecretReference) ([]runtimeSecretValue, error)
	scope          context.Context
}

var (
	errTargetDenied = errors.New("target is outside the approved origin or endpoints")
	errRedirect     = errors.New("target returned a redirect")
)

// NewTargetClient requires an independent IP/port policy and a fresh authorization
// callback bound to the node, command and fencing token. Use the lease context for requests.
func NewTargetClient(origin string, endpoints []netip.AddrPort, authorize func(context.Context) error) (*TargetClient, error) {
	u, err := url.Parse(origin)
	if err != nil || u.Path != "" || u.RawQuery != "" || u.ForceQuery ||
		strings.Contains(origin, "#") || authorize == nil || len(endpoints) == 0 {
		return nil, errTargetDenied
	}
	port, ok := targetPort(u)
	if !ok {
		return nil, errTargetDenied
	}
	allowed := make(map[netip.AddrPort]struct{}, len(endpoints))
	for _, endpoint := range endpoints {
		addr := endpoint.Addr().Unmap()
		if !addr.IsValid() || addr.Zone() != "" || addr.IsUnspecified() || addr.IsMulticast() ||
			endpoint.Port() != port {
			return nil, errTargetDenied
		}
		allowed[netip.AddrPortFrom(addr, port)] = struct{}{}
	}
	return &TargetClient{
		scheme: u.Scheme, host: strings.ToLower(u.Hostname()), port: port, allowed: allowed,
		lookup: net.DefaultResolver.LookupNetIP, authorize: authorize,
	}, nil
}

func targetPort(u *url.URL) (uint16, bool) {
	if u == nil || u.User != nil || u.Opaque != "" || u.Fragment != "" ||
		u.Hostname() == "" || strings.ContainsAny(u.Hostname(), "%/\\") || strings.HasSuffix(u.Host, ":") {
		return 0, false
	}
	if u.Scheme != "http" && u.Scheme != "https" {
		return 0, false
	}
	if explicit := u.Port(); explicit != "" {
		port, err := strconv.ParseUint(explicit, 10, 16)
		return uint16(port), err == nil && port != 0 && explicit == strconv.FormatUint(port, 10)
	}
	if u.Scheme == "https" {
		return 443, true
	}
	return 80, true
}

// Do never forwards a redirect. The caller must close the body on success.
func (c *TargetClient) Do(req *http.Request) (*http.Response, error) {
	return c.do(req, 0)
}

func (c *TargetClient) do(req *http.Request, connectTimeout time.Duration) (*http.Response, error) {
	port, ok := targetPort(req.URL)
	if !ok || req.URL.Scheme != c.scheme || !strings.EqualFold(req.URL.Hostname(), c.host) ||
		port != c.port || (req.Host != "" && req.Host != req.URL.Host) ||
		req.Method == http.MethodConnect || req.Header.Get("Upgrade") != "" {
		if req.Body != nil {
			req.Body.Close()
		}
		return nil, errTargetDenied
	}
	if c.scope == nil {
		return c.roundTrip(req, connectTimeout)
	}
	if err := c.scope.Err(); err != nil {
		if req.Body != nil {
			req.Body.Close()
		}
		return nil, err
	}
	ctx, cancel := context.WithCancel(req.Context())
	stop := context.AfterFunc(c.scope, cancel)
	release := func() {
		stop()
		cancel()
	}
	response, err := c.roundTrip(req.WithContext(ctx), connectTimeout)
	if err != nil {
		release()
		return nil, err
	}
	response.Body = &scopedResponseBody{ReadCloser: response.Body, release: release}
	return response, nil
}

type scopedResponseBody struct {
	io.ReadCloser
	release func()
}

func (body *scopedResponseBody) Close() error {
	defer body.release()
	return body.ReadCloser.Close()
}

func (c *TargetClient) roundTrip(req *http.Request, connectTimeout time.Duration) (*http.Response, error) {
	transport := &http.Transport{
		DisableKeepAlives:   true,
		TLSHandshakeTimeout: connectTimeout,
		DialContext: func(_ context.Context, network, address string) (net.Conn, error) {
			// The transport detaches dialing from the request deadline to support pooling.
			// Every dial here belongs to exactly one request.
			ctx := req.Context()
			if connectTimeout > 0 {
				bounded, cancel := context.WithTimeout(ctx, connectTimeout)
				defer cancel()
				ctx = bounded
			}
			return c.dial(ctx, network, address)
		},
	}
	resp, err := transport.RoundTrip(req)
	if err != nil {
		return nil, err
	}
	if resp.StatusCode == http.StatusSwitchingProtocols {
		resp.Body.Close()
		return nil, errTargetDenied
	}
	if resp.StatusCode >= 300 && resp.StatusCode < 400 {
		resp.Body.Close()
		return nil, errRedirect
	}
	return resp, nil
}

func (c *TargetClient) dial(ctx context.Context, network, address string) (net.Conn, error) {
	host, port, err := net.SplitHostPort(address)
	if err != nil || !strings.EqualFold(host, c.host) || port != strconv.Itoa(int(c.port)) {
		return nil, errTargetDenied
	}

	addresses := []netip.Addr{}
	if literal, err := netip.ParseAddr(c.host); err == nil {
		addresses = append(addresses, literal)
	} else {
		addresses, err = c.lookup(ctx, "ip", c.host)
		if err != nil {
			return nil, errTargetDenied
		}
	}
	if len(addresses) == 0 {
		return nil, errTargetDenied
	}
	for _, addr := range addresses {
		if _, ok := c.allowed[netip.AddrPortFrom(addr.Unmap(), c.port)]; !ok {
			return nil, errTargetDenied
		}
	}

	if err := c.authorize(ctx); err != nil {
		return nil, err
	}
	if c.scope != nil {
		if err := c.scope.Err(); err != nil {
			return nil, err
		}
	}
	pinned := netip.AddrPortFrom(addresses[0].Unmap(), c.port)
	return (&net.Dialer{}).DialContext(ctx, network, pinned.String())
}
