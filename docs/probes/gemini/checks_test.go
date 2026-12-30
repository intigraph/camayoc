package server

import (
	"encoding/json"
	"net/http"
	"net/url"
	"regexp"
)

const callback = "https://relay.example.invalid/r/synthetic"
const resource = "https://connector.example.invalid/mcp/"

func callbackCode(status int, location, state string) string {
	u, err := url.Parse(location)
	if status != http.StatusFound || err != nil || u.Fragment != "" || state == "" {
		return ""
	}
	q, err := url.ParseQuery(u.RawQuery)
	u.RawQuery = ""
	if err != nil || u.String() != callback || len(q["code"]) != 1 ||
		len(q["state"]) != 1 || q.Get("state") != state || q.Has("error") {
		return ""
	}
	return q.Get("code")
}

func refusedToken(status int, body []byte) bool {
	if status != http.StatusBadRequest {
		return false
	}
	var fields map[string]json.RawMessage
	if json.Unmarshal(body, &fields) == nil {
		var kind string
		return json.Unmarshal(fields["error"], &kind) == nil &&
			kind == "invalid_grant" && fields["access_token"] == nil &&
			fields["refresh_token"] == nil && fields["id_token"] == nil
	}
	return regexp.MustCompile(`^Error 400: invalid_grant - [^{}\r\n]+\n?$`).Match(body) && !regexp.MustCompile(`(?i)(access|refresh|id)_token`).Match(body)
}
