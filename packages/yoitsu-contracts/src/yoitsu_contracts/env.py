from __future__ import annotations

import base64
import os


def api_key_headers(api_key_env: str) -> dict[str, str]:
    api_key = os.environ.get(api_key_env, "")
    if not api_key:
        return {}
    return {"X-API-Key": api_key}


def build_git_auth_env(git_token_env: str) -> dict[str, str]:
    token = os.environ.get(git_token_env, "") if git_token_env else ""
    if not token:
        return {}

    auth = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("utf-8")
    return {
        "GITHUB_TOKEN": token,
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "http.extraHeader",
        "GIT_CONFIG_VALUE_0": "",
        "GIT_CONFIG_KEY_1": "http.extraHeader",
        "GIT_CONFIG_VALUE_1": f"AUTHORIZATION: basic {auth}",
    }
