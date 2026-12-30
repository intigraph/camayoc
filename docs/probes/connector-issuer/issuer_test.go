// The real tsidp HTTP handlers on loopback, for probe.py.
//
// run.sh copies this file into tsidp's server/ package at the pinned commit.
// Only WhoIs is fake. Each listener reports the peer address that tsidp would
// see on one network path, and hands over the connection as tsidp's main does.
package server

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/netip"
	"os"
	"sync"
	"testing"
	"time"

	"tailscale.com/client/local"
	"tailscale.com/client/tailscale/apitype"
	"tailscale.com/ipn"
	"tailscale.com/tailcfg"
)

const (
	operatorAddr  = "100.64.0.7"
	strangerAddr  = "100.64.0.8"
	connectorAddr = "100.64.0.9"
	relayAddr     = "100.64.0.10"
	unknownAddr   = "100.64.0.99" // WhoIs has no such node
)

type peer struct {
	node      tailcfg.NodeID
	user      tailcfg.UserID
	login     string
	resources []string
}

// tailnet answers WhoIs from a table, and with 404 for an address outside it.
type tailnet struct {
	mu    sync.Mutex
	peers map[string]*peer
}

func (n *tailnet) RoundTrip(req *http.Request) (*http.Response, error) {
	addr := req.URL.Query().Get("addr")
	if ap, err := netip.ParseAddrPort(addr); err == nil {
		addr = ap.Addr().String()
	}
	n.mu.Lock()
	defer n.mu.Unlock()
	p := n.peers[addr]
	if req.URL.Path != "/localapi/v0/whois" || p == nil {
		return &http.Response{StatusCode: 404, Body: io.NopCloser(bytes.NewReader(nil))}, nil
	}
	who := &apitype.WhoIsResponse{
		Node: &tailcfg.Node{ID: p.node, User: p.user, Name: fmt.Sprintf("node-%d.example.invalid.", p.node),
			Addresses: []netip.Prefix{netip.PrefixFrom(netip.MustParseAddr(addr), 32)}},
		UserProfile: &tailcfg.UserProfile{ID: p.user, LoginName: p.login},
	}
	if len(p.resources) > 0 {
		rule, err := json.Marshal(capRule{Users: []string{p.login}, Resources: p.resources})
		if err != nil {
			return nil, err
		}
		who.CapMap = tailcfg.PeerCapMap{tailcfg.PeerCapabilityTsIDP: {tailcfg.RawMessage(rule)}}
	}
	body, err := json.Marshal(who)
	return &http.Response{StatusCode: 200, Body: io.NopCloser(bytes.NewReader(body))}, err
}

type pathConn struct {
	net.Conn
	addr net.Addr
}

func (c pathConn) RemoteAddr() net.Addr { return c.addr }

// pathListener accepts on loopback and reports the peer address of one path.
type pathListener struct {
	net.Listener
	peer   string // empty keeps the loopback address
	funnel bool
}

func (l pathListener) Accept() (net.Conn, error) {
	c, err := l.Listener.Accept()
	if err != nil || l.peer == "" {
		return c, err
	}
	c = pathConn{c, net.TCPAddrFromAddrPort(netip.AddrPortFrom(netip.MustParseAddr(l.peer), 40000))}
	if l.funnel {
		// tsnet wraps the relay's connection. RemoteAddr stays the relay's.
		c = &ipn.FunnelConn{Conn: c, Src: netip.MustParseAddrPort("203.0.113.7:443")}
	}
	return c, nil
}

func TestConnectorIssuer(t *testing.T) {
	var setup struct {
		Host               string
		Operator, Stranger tailcfg.UserID
	}
	in := json.NewDecoder(os.Stdin)
	if err := in.Decode(&setup); err != nil {
		t.Fatal(err)
	}
	log.SetOutput(io.Discard)

	who := &tailnet{peers: map[string]*peer{
		operatorAddr:  {node: 7, user: setup.Operator, login: "operator@example.invalid"},
		strangerAddr:  {node: 8, user: setup.Stranger, login: "stranger@example.invalid"},
		connectorAddr: {node: 9, user: 9, login: "connector-host@example.invalid"},
		relayAddr:     {node: 10, user: 10, login: "relay@example.invalid"},
	}}
	s := New(&local.Client{Transport: who}, t.TempDir(), true, false, false)
	s.SetServerURL(setup.Host, 443)

	urls := map[string]string{}
	for name, l := range map[string]pathListener{
		"operator": {peer: operatorAddr},
		"stranger": {peer: strangerAddr},
		"node":     {peer: connectorAddr},
		"funnel":   {peer: relayAddr, funnel: true},
		"unknown":  {peer: unknownAddr},
		"loopback": {},
	} {
		ln, err := net.Listen("tcp", "127.0.0.1:0")
		if err != nil {
			t.Fatal(err)
		}
		l.Listener = ln
		srv := &http.Server{Handler: s, ConnContext: func(ctx context.Context, c net.Conn) context.Context {
			return context.WithValue(ctx, CtxConn{}, c)
		}}
		go srv.Serve(l)
		defer srv.Close()
		urls[name] = "http://" + ln.Addr().String()
	}
	out := json.NewEncoder(os.Stdout)
	if err := out.Encode(urls); err != nil {
		t.Fatal(err)
	}

	for {
		var cmd struct {
			Op, Peer, Token string
			Resources       []string
		}
		if err := in.Decode(&cmd); err == io.EOF {
			return
		} else if err != nil {
			t.Fatal(err)
		}
		done := false
		switch cmd.Op {
		case "grant": // replaces the peer's grant, and an empty list removes it
			who.mu.Lock()
			if p := who.peers[cmd.Peer]; p != nil {
				p.resources, done = cmd.Resources, true
			}
			who.mu.Unlock()
		case "expire": // the lifetime is a constant, so move this token's end into the past
			s.mu.Lock()
			if ar := s.accessToken[cmd.Token]; ar != nil {
				ar.ValidTill, done = time.Now().Add(-time.Second), true
			}
			s.mu.Unlock()
		}
		if err := out.Encode(done); err != nil {
			t.Fatal(err)
		}
	}
}
