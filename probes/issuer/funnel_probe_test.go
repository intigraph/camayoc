// Issuer probe, candidate A (tsidp): what an off-tailnet caller sees.
//
// Copy this file into tsidp's server/ package at the pinned commit and run
//
//	go test ./server -run TestIssuerProbeFunnel -v
//
// Every request carries Tailscale-Funnel-Request, the marker tsidp's own
// isFunnelRequest() reads, so it reaches the same branches a request from
// Anthropic's cloud would reach through Tailscale Funnel. No tailnet, key or
// network is used. Each row prints the observed status and body; a reader
// compares them to the expectations in README.md.
package server

import (
	"encoding/json"
	"io"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
)

func TestIssuerProbeFunnel(t *testing.T) {
	s := &IDPServer{
		serverURL:   "https://idp.example.ts.net",
		loopbackURL: "http://localhost:8080",
		funnelClients: map[string]*FunnelClient{
			"static-claude": {
				ID:           "static-claude",
				Secret:       "probe-secret",
				Name:         "claude connector probe",
				RedirectURIs: []string{"https://claude.ai/api/mcp/auth_callback"},
			},
		},
		code:         map[string]*AuthRequest{},
		accessToken:  map[string]*AuthRequest{},
		refreshToken: map[string]*AuthRequest{},
	}
	h := s.newMux()

	do := func(method, path string, form url.Values, basic bool) (int, string) {
		var body io.Reader
		if form != nil {
			body = strings.NewReader(form.Encode())
		}
		req := httptest.NewRequest(method, path, body)
		req.RemoteAddr = "203.0.113.7:443"
		req.Header.Set("Tailscale-Funnel-Request", "true")
		if form != nil {
			req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		}
		if basic {
			req.SetBasicAuth("static-claude", "probe-secret")
		}
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		return rec.Code, strings.TrimSpace(rec.Body.String())
	}

	// 1. Authorization-server discovery over Funnel.
	code, body := do("GET", "/.well-known/oauth-authorization-server", nil, false)
	var md map[string]any
	if err := json.Unmarshal([]byte(body), &md); err != nil {
		t.Fatalf("metadata not JSON: %v", err)
	}
	t.Logf("discovery status=%d registration_endpoint=%v client_id_metadata_document_supported=%v token_endpoint_auth_methods_supported=%v code_challenge_methods_supported=%v scopes_supported=%v",
		code, md["registration_endpoint"], md["client_id_metadata_document_supported"],
		md["token_endpoint_auth_methods_supported"], md["code_challenge_methods_supported"], md["scopes_supported"])

	// 1b. Control: the same discovery request from inside the tailnet. If
	// this also lacks registration_endpoint, row 1 proves nothing about Funnel.
	ctl := httptest.NewRequest("GET", "/.well-known/oauth-authorization-server", nil)
	ctl.RemoteAddr = "100.64.0.7:443"
	ctlRec := httptest.NewRecorder()
	h.ServeHTTP(ctlRec, ctl)
	var ctlMD map[string]any
	if err := json.Unmarshal(ctlRec.Body.Bytes(), &ctlMD); err != nil {
		t.Fatalf("control metadata not JSON: %v", err)
	}
	t.Logf("control (tailnet) discovery status=%d registration_endpoint=%v", ctlRec.Code, ctlMD["registration_endpoint"])

	// 2. Dynamic client registration over Funnel (Claude's "Automatic registration").
	code, body = do("POST", "/register", nil, false)
	t.Logf("register status=%d body=%s", code, body)

	// 3. The authorize endpoint over Funnel (a browser that is not on the tailnet).
	q := url.Values{
		"client_id":             {"static-claude"},
		"redirect_uri":          {"https://claude.ai/api/mcp/auth_callback"},
		"response_type":         {"code"},
		"code_challenge":        {"E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"},
		"code_challenge_method": {"S256"},
		"state":                 {"probe"},
	}
	code, body = do("GET", "/authorize?"+q.Encode(), nil, false)
	t.Logf("authorize status=%d body=%s", code, body)

	// 4. The token endpoint over Funnel with a static client (Claude's cloud
	// performing the code exchange). An unknown code must fail on the code,
	// not on the transport: invalid_grant proves the endpoint is reachable.
	code, body = do("POST", "/token", url.Values{
		"grant_type":    {"authorization_code"},
		"code":          {"not-a-real-code"},
		"redirect_uri":  {"https://claude.ai/api/mcp/auth_callback"},
		"code_verifier": {"dBjftJeZ4CVP-mJ92K9mHv8AmaS8oCtQ8jrCALjj"},
	}, true)
	t.Logf("token status=%d body=%s", code, body)

	// 5. Introspection over Funnel with an unknown token.
	code, body = do("POST", "/introspect", url.Values{"token": {"not-a-real-token"}}, true)
	t.Logf("introspect status=%d body=%s", code, body)
}
