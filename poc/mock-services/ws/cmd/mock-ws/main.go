package main

import (
	"context"
	"encoding/json"
	"flag"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	mockws "github.com/chkch/PTS/poc/mock-ws"
)

func main() {
	address := flag.String("addr", "127.0.0.1:0", "loopback listen address")
	useTLS := flag.Bool("tls", false, "serve TLS with a throwaway authority for 127.0.0.1")
	flag.Parse()
	host, _, err := net.SplitHostPort(*address)
	if err != nil || host != "127.0.0.1" {
		log.Fatal("mock requires IPv4 loopback")
	}
	listener, err := net.Listen("tcp", *address)
	if err != nil {
		log.Fatal(err)
	}
	if listener.Addr().(*net.TCPAddr).Port == 50002 {
		listener.Close()
		log.Fatal("reserved port")
	}
	// Read and write timeouts would cut upgraded connections; the handler owns deadlines.
	handler := mockws.NewHandler().(*mockws.Handler)
	announce := map[string]any{"address": "http://" + listener.Addr().String()}
	var secure net.Listener = listener
	if *useTLS {
		secure, err = handler.TLSListener(listener)
		if err != nil {
			log.Fatal(err)
		}
		announce["address"] = "https://" + listener.Addr().String()
		announce["ca"] = string(handler.AuthorityPEM())
	}
	server := &http.Server{Handler: handler, ReadHeaderTimeout: 2 * time.Second, IdleTimeout: 5 * time.Second}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	go func() {
		<-ctx.Done()
		shutdown, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		if server.Shutdown(shutdown) != nil {
			server.Close()
		}
	}()
	json.NewEncoder(os.Stdout).Encode(announce)
	if err := server.Serve(secure); err != nil && err != http.ErrServerClosed {
		log.Fatal(err)
	}
}
