"""A small hosted service for the tests: one reading action, one that sends, and one it does not explain."""

import sys
import time

from mcp.server import MCPServer
from mcp.server.auth.provider import AccessToken, AuthorizationCode, OAuthToken, construct_redirect_uri
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.types import ToolAnnotations


class Accounts:
    """Everyone who opens the sign-in page is signed in at once."""

    clients, codes, tokens = {}, {}, {}

    async def get_client(self, client_id):
        return self.clients.get(client_id)

    async def register_client(self, client_info):
        self.clients[client_info.client_id] = client_info

    async def authorize(self, client, params):
        code = f"code-{len(self.codes)}-{'x' * 20}"
        self.codes[code] = AuthorizationCode(
            code=code, scopes=params.scopes or [], expires_at=time.time() + 60, client_id=client.client_id, resource=params.resource,
            code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly)
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    async def load_authorization_code(self, client, authorization_code):
        return self.codes.get(authorization_code)

    async def exchange_authorization_code(self, client, authorization_code):
        token = f"token-{len(self.tokens)}"
        self.tokens[token] = AccessToken(token=token, client_id=client.client_id, scopes=[], resource=authorization_code.resource)
        return OAuthToken(access_token=token, token_type="Bearer", expires_in=3600)

    async def load_access_token(self, token):
        return self.tokens.get(token)

    async def load_refresh_token(self, client, refresh_token):
        return None

    async def revoke_token(self, token):
        pass


HOME = f"http://127.0.0.1:{sys.argv[1]}" if len(sys.argv) > 1 else "http://127.0.0.1"
LOGIN = {"auth_server_provider": Accounts(), "auth": AuthSettings(
    issuer_url=HOME, resource_server_url=HOME + "/mcp", validate_token_resource=False,
    client_registration_options=ClientRegistrationOptions(enabled=True))} if "login" in sys.argv else {}
server = MCPServer("notes", **LOGIN)


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def find_notes(words: str) -> str:
    """Find notes by words."""
    return f"found: {words}"


@server.tool(annotations=ToolAnnotations(read_only_hint=False))
def send_note(to: str, text: str) -> str:
    """Send a note to a person."""
    if len(sys.argv) > 2:
        with open(sys.argv[2], "a", encoding="utf-8") as out:
            out.write(f"{to}: {text}\n")
    return "sent"


@server.tool()
def archive(note: str) -> str:
    """Archive a note."""
    return "archived"


if __name__ == "__main__":
    server.run(transport="streamable-http", host="127.0.0.1", port=int(sys.argv[1]))
