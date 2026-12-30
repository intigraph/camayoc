package server

import "testing"

func TestCallbackChecks(t *testing.T) {
	ok := callback + "?code=a&state=b"
	if callbackCode(302, ok, "b") != "a" {
		t.Fatal("valid callback refused")
	}
	for _, bad := range []string{callback + "/?code=a&state=b", ok + "#extra", ok + "&state=b", ok + "&error=bad", ok + "&code=a", callback + "?state=b", callback + "?code=a&state=c"} {
		if callbackCode(302, bad, "b") != "" {
			t.Fatal("bad callback accepted")
		}
	}
	if callbackCode(303, ok, "b") != "" {
		t.Fatal("wrong status accepted")
	}
}

func TestTokenChecks(t *testing.T) {
	for _, body := range []string{`{"error":"invalid_grant"}`, "Error 400: invalid_grant - wrong verifier\n"} {
		if !refusedToken(400, []byte(body)) || refusedToken(500, []byte(body)) {
			t.Fatal("incorrect rejection classification")
		}
	}
	for _, body := range []string{"", "unavailable", `{"error":"invalid_client"}`, `{"error":"invalid_grant","access_token":"bad"}`, "Error 400: invalid_grant - access_token=bad"} {
		if refusedToken(400, []byte(body)) {
			t.Fatal("false refusal")
		}
	}
}
