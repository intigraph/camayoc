package server

import (
	"encoding/json"
	"io"
	"log"
	"net/http/httptest"
	"net/netip"
	"os/exec"
	"strings"
	"testing"

	"tailscale.com/client/tailscale/apitype"
	"tailscale.com/tailcfg"
)

func TestGeminiProbe(t *testing.T) {
	const callback = "https://relay.example.invalid/r/synthetic"
	const resource = "https://connector.example.invalid/mcp/"
	const login = "user@example.invalid"
	old := log.Writer()
	log.SetOutput(io.Discard)
	defer log.SetOutput(old)
	who := &apitype.WhoIsResponse{
		Node:        &tailcfg.Node{ID: 7, User: 1, Name: "browser.example.invalid.", Addresses: []netip.Prefix{netip.MustParsePrefix("100.64.0.7/32")}},
		UserProfile: &tailcfg.UserProfile{ID: 1, LoginName: login, DisplayName: "Synthetic"},
		CapMap:      tailcfg.PeerCapMap{"tailscale.com/cap/tsidp": {mustMarshalJSON(t, capRule{Users: []string{login}, Resources: []string{resource}})}},
	}
	s := setupTestServer(t, newTestWhoIsClient(t, who, false))
	client := s.funnelClients["test-client"]
	client.RedirectURI = ""
	client.RedirectURIs = []string{callback}
	mux := s.newMux()

	cmd := exec.CommandContext(t.Context(), "python3", "-I", "client.py")
	in, err := cmd.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	out, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err = cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() {
		in.Close()
		if err := cmd.Wait(); err != nil {
			t.Error("OAuthLib client failed")
		}
	}()
	send := json.NewEncoder(in)
	recv := json.NewDecoder(out)
	if send.Encode(map[string]string{"issuer": s.serverURL, "callback": callback, "client": client.ID, "resource": resource}) != nil {
		t.Fatal("client setup failed")
	}
	for _, step := range []struct {
		name     string
		exchange bool
		status   int
		refusal  string
	}{
		{"changed-callback", false, 400, "invalid_request - redirect_uri mismatch"},
		{"valid", false, 302, ""},
		{"valid", true, 200, ""},
		{"refresh-allowed", true, 200, ""},
		{"refresh-revoked", true, 400, "invalid_grant - previously granted resources are no longer authorized"},
		{"wrong-verifier", false, 302, ""},
		{"wrong-verifier", true, 400, "invalid_grant - code verification failed"},
		{"changed-exchange-uri", false, 302, ""},
		{"changed-exchange-uri", true, 400, "invalid_request - redirect_uri mismatch"},
		{"no-challenge", false, 302, ""},
		{"no-challenge", true, 400, "invalid_grant - code_verifier sent but no code_challenge was used"},
	} {
		var msg struct{ Case, URI, Form string }
		if recv.Decode(&msg) != nil || msg.Case != step.name {
			t.Fatalf("%s: client request failed", step.name)
		}
		rec := httptest.NewRecorder()
		stage := "authorize"
		if step.exchange {
			stage = "token"
			req := httptest.NewRequest("POST", "/token", strings.NewReader(msg.Form))
			req.RemoteAddr = "203.0.113.7:443"
			req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
			req.Header.Set("Tailscale-Funnel-Request", "true")
			req.SetBasicAuth(client.ID, client.Secret)
			if step.name == "refresh-revoked" {
				current := *who
				current.CapMap = nil
				s.lc = newTestWhoIsClient(t, &current, false)
			}
			mux.ServeHTTP(rec, req)
			if step.name == "refresh-revoked" {
				s.lc = newTestWhoIsClient(t, who, false)
			}
		} else {
			req := httptest.NewRequest("GET", msg.URI, nil)
			req.RemoteAddr = "100.64.0.7:443"
			mux.ServeHTTP(rec, req)
		}
		t.Logf("%s %s status=%d", step.name, stage, rec.Code)
		if rec.Code != step.status || (step.refusal != "" && rec.Body.String() != "Error 400: "+step.refusal) {
			t.Errorf("%s %s: unexpected issuer response", step.name, stage)
		}
		if step.status == 200 {
			var token oidcTokenResponse
			if json.Unmarshal(rec.Body.Bytes(), &token) != nil {
				t.Fatal("invalid token response")
			}
			grant := s.accessToken[token.AccessToken]
			if grant == nil || len(grant.Resources) != 1 || grant.Resources[0] != resource {
				t.Fatal("access token missing exact resource grant")
			}
		}
		locations := rec.Header().Values("Location")
		if (step.status == 302 && len(locations) != 1) || (step.status != 302 && len(locations) != 0) {
			t.Fatal("unexpected redirect count")
		}
		if send.Encode(map[string]string{"location": rec.Header().Get("Location"), "body": rec.Body.String()}) != nil {
			t.Fatal("client response failed")
		}
	}
}
