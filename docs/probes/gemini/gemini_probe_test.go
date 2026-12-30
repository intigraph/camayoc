package server

import (
	"context"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"testing"

	"golang.org/x/oauth2"
	"tailscale.com/client/local"
)

const issuer = "https://issuer.example.invalid"
const browser = "100.64.0.7:443"

func syntheticIdentity(t *testing.T) *local.Client {
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/localapi/v0/whois" || r.URL.Query().Get("addr") != browser {
			t.Error("unexpected LocalAPI request")
			w.WriteHeader(404)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		io.WriteString(w, `{"Node":{"ID":7,"User":1,"Name":"browser.example.invalid.","Addresses":["100.64.0.7/32"]},
        "UserProfile":{"ID":1,"LoginName":"user@example.invalid","DisplayName":"Synthetic"},
        "CapMap":{"tailscale.com/cap/tsidp":[{"users":["user@example.invalid"],"resources":["`+resource+`"]}]}}`)
	}))
	t.Cleanup(api.Close)
	return &local.Client{UseSocketOnly: true, Dial: func(ctx context.Context, _, _ string) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, "tcp", api.Listener.Addr().String())
	}}
}

type funnelTransport struct{ mux http.Handler }

func (f funnelTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	defer r.Body.Close()
	req := r.Clone(r.Context())
	req.RemoteAddr = "203.0.113.7:443"
	req.Header.Set("Tailscale-Funnel-Request", "true")
	rec := httptest.NewRecorder()
	f.mux.ServeHTTP(rec, req)
	return rec.Result(), nil
}

func TestGeminiProbe(t *testing.T) {
	old := log.Writer()
	log.SetOutput(io.Discard)
	defer log.SetOutput(old)
	t.Chdir(t.TempDir())
	cfg := oauth2.Config{ClientID: "static-probe", ClientSecret: "synthetic", RedirectURL: callback,
		Endpoint: oauth2.Endpoint{AuthURL: issuer + "/authorize", TokenURL: issuer + "/token", AuthStyle: oauth2.AuthStyleInHeader},
		Scopes:   []string{"openid"}}
	s := &IDPServer{serverURL: issuer, loopbackURL: "http://localhost:8080", lc: syntheticIdentity(t),
		funnelClients: map[string]*FunnelClient{cfg.ClientID: {ID: cfg.ClientID, Secret: cfg.ClientSecret, Name: "Synthetic", RedirectURIs: []string{callback}}},
		code:          map[string]*AuthRequest{}, accessToken: map[string]*AuthRequest{}, refreshToken: map[string]*AuthRequest{}}
	mux := s.newMux()
	client := &http.Client{Transport: funnelTransport{mux}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	ctx := context.WithValue(t.Context(), oauth2.HTTPClient, client)
	target := oauth2.SetAuthURLParam("resource", resource)
	authorize := func(c oauth2.Config, state, verifier string) *httptest.ResponseRecorder {
		req := httptest.NewRequest("GET", c.AuthCodeURL(state, oauth2.S256ChallengeOption(verifier), target), nil)
		req.RemoteAddr = browser
		rec := httptest.NewRecorder()
		mux.ServeHTTP(rec, req)
		return rec
	}
	changed := cfg
	changed.RedirectURL += "/"
	t.Run("changed-callback", func(t *testing.T) {
		rec := authorize(changed, oauth2.GenerateVerifier(), oauth2.GenerateVerifier())
		if rec.Code != 400 || len(rec.Header().Values("Location")) != 0 {
			t.Fatalf("expected refusal without redirect, status=%d", rec.Code)
		}
	})
	seen := map[string]bool{}
	for _, name := range []string{"valid", "wrong-verifier", "changed-exchange-uri"} {
		t.Run(name, func(t *testing.T) {
			state, verifier := oauth2.GenerateVerifier(), oauth2.GenerateVerifier()
			rec := authorize(cfg, state, verifier)
			code := callbackCode(rec.Code, rec.Header().Get("Location"), state)
			if code == "" || seen[code] || len(rec.Header().Values("Location")) != 1 {
				t.Fatalf("expected fresh callback and state, status=%d", rec.Code)
			}
			seen[code] = true
			c := cfg
			if name == "wrong-verifier" {
				verifier = oauth2.GenerateVerifier()
			}
			if name == "changed-exchange-uri" {
				c = changed
			}
			token, err := c.Exchange(ctx, code, oauth2.VerifierOption(verifier), target)
			if name == "valid" {
				if err != nil || token == nil || !token.Valid() {
					t.Fatal("valid exchange failed")
				}
				return
			}
			rejection, ok := err.(*oauth2.RetrieveError)
			if token != nil || !ok || !refusedToken(rejection.Response.StatusCode, rejection.Body) {
				t.Fatal("expected explicit grant refusal without token")
			}
		})
	}
}
