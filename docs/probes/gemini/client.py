"""OAuthLib client for the in-process issuer test. Only pipes carry protocol data."""

import json
import secrets
import sys
from urllib.parse import parse_qs, urlsplit

from oauthlib.oauth2 import WebApplicationClient


def require(condition):
    if not condition:
        raise ValueError("unexpected OAuth response")


def request(**fields):
    print(json.dumps(fields), flush=True)
    return json.loads(input())


def probe():
    config = json.loads(input())
    callback = config["callback"]
    resource = config["resource"]
    seen = set()
    for case in ("changed-callback", "valid", "wrong-verifier", "changed-exchange-uri", "no-challenge"):
        client = WebApplicationClient(config["client"])
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        pkce = {} if case == "no-challenge" else {
            "code_challenge": client.create_code_challenge(verifier, "S256"),
            "code_challenge_method": "S256",
        }
        uri = client.prepare_request_uri(
            config["issuer"] + "/authorize",
            redirect_uri=callback + ("/" if case == "changed-callback" else ""),
            state=state,
            scope=["openid"],
            resource=resource,
            **pkce,
        )
        if case == "no-challenge":
            require("code_challenge" not in parse_qs(urlsplit(uri).query, keep_blank_values=True))
        reply = request(case=case, uri=uri)
        if case == "changed-callback":
            require(not reply["location"])
            continue
        location = reply["location"]
        require(location.startswith(callback + "?") and "#" not in location)
        params = client.parse_request_uri_response(location, state=state)
        code = params["code"]
        require(code and code not in seen)
        require(parse_qs(urlsplit(location).query, keep_blank_values=True)
                == {"code": [code], "state": [state]})
        seen.add(code)
        form = client.prepare_request_body(
            code=code,
            redirect_uri=callback + ("/" if case == "changed-exchange-uri" else ""),
            code_verifier=secrets.token_urlsafe(48) if case == "wrong-verifier" else verifier,
            resource=resource,
            include_client_id=False,
        )
        require(parse_qs(form).get("resource") == [resource])
        if case == "no-challenge":
            require(parse_qs(form).get("code_verifier") == [verifier])
        reply = request(case=case, form=form)
        if case == "valid":
            token = client.parse_request_body_response(reply["body"])
            for refresh in ("refresh-allowed", "refresh-revoked"):
                require(token["access_token"] and token["token_type"].lower() == "bearer")
                form = client.prepare_refresh_body(refresh_token=token["refresh_token"])
                require("resource" not in parse_qs(form, keep_blank_values=True))
                reply = request(case=refresh, form=form)
                if refresh == "refresh-allowed":
                    token = client.parse_request_body_response(reply["body"])


if __name__ == "__main__":
    try:
        probe()
    except Exception as error:
        sys.exit(type(error).__name__)
