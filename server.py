"""
Hacker News MCP Server — Post stories and comments to HN.

The ONLY MCP server that can WRITE to Hacker News (all others are read-only).
Uses session-based auth with FNID CSRF tokens.

Environment variables:
  HN_USERNAME - Your Hacker News username
  HN_PASSWORD - Your Hacker News password

Usage with Claude Desktop / Cursor:
  {
    "mcpServers": {
      "hackernews": {
        "command": "python3",
        "args": ["/path/to/hn-mcp/server.py"],
        "env": {
          "HN_USERNAME": "your_hn_username",
          "HN_PASSWORD": "your_hn_password"
        }
      }
    }
  }
"""

import os
import time
import json
import pickle
import asyncio
from pathlib import Path
from html.parser import HTMLParser
from typing import Optional

import httpx
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field

# ── Config ───────────────────────────────────────────────────────────
BASE_URL = "https://news.ycombinator.com"
COOKIE_PATH = Path.home() / ".hn-mcp-cookies.pkl"
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"

HN_USERNAME = os.environ.get("HN_USERNAME", "")
HN_PASSWORD = os.environ.get("HN_PASSWORD", "")

# ── FNID (CSRF token) extractor ─────────────────────────────────────
class FNIDExtractor(HTMLParser):
    """Extracts the hidden 'fnid' CSRF token from HN forms."""
    fnid: Optional[str] = None
    def handle_starttag(self, tag, attrs):
        if tag.lower() == "input" and ("name", "fnid") in attrs:
            self.fnid = dict(attrs).get("value")

class HMACExtractor(HTMLParser):
    """Extracts the hidden 'hmac' token from HN comment forms."""
    hmac: Optional[str] = None
    def handle_starttag(self, tag, attrs):
        if tag.lower() == "input" and ("name", "hmac") in attrs:
            self.hmac = dict(attrs).get("value")

# ── Session management ───────────────────────────────────────────────
_client: Optional[httpx.AsyncClient] = None


async def get_client() -> httpx.AsyncClient:
    """Get or create an authenticated HTTP client."""
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=30.0,
        )
        # Try to load saved cookies
        if COOKIE_PATH.exists():
            try:
                with open(COOKIE_PATH, "rb") as f:
                    cookies = pickle.load(f)
                    _client.cookies = cookies
            except Exception:
                pass
    return _client


def save_cookies(client: httpx.AsyncClient):
    """Persist cookies to disk for reuse across sessions."""
    try:
        with open(COOKIE_PATH, "wb") as f:
            pickle.dump(client.cookies, f)
    except Exception:
        pass


async def hn_do_login(username: str, password: str) -> tuple[bool, str]:
    """Login to HN and return (success, message)."""
    client = await get_client()
    resp = await client.post(
        f"{BASE_URL}/login",
        data={"acct": username, "pw": password},
    )
    save_cookies(client)
    # HN redirects to /news on success, shows login form on failure
    if "Bad login" in resp.text or "login" in str(resp.url).split("/")[-1]:
        return False, "Login failed. Check your HN_USERNAME and HN_PASSWORD."
    return True, f"Logged in as {username}"


async def hn_get_fnid(path: str = "/submit") -> Optional[str]:
    """Fetch a page and extract the FNID CSRF token."""
    client = await get_client()
    resp = await client.get(f"{BASE_URL}{path}")
    extractor = FNIDExtractor()
    extractor.feed(resp.text)
    return extractor.fnid


async def hn_get_hmac(item_id: str) -> Optional[str]:
    """Fetch a comment form and extract the HMAC token."""
    client = await get_client()
    resp = await client.get(f"{BASE_URL}/item?id={item_id}")
    extractor = HMACExtractor()
    extractor.feed(resp.text)
    return extractor.hmac


# ── MCP Server ───────────────────────────────────────────────────────
mcp = FastMCP("hackernews_mcp")


class LoginInput(BaseModel):
    username: Optional[str] = Field(None, description="HN username. Uses HN_USERNAME env var if not provided.")
    password: Optional[str] = Field(None, description="HN password. Uses HN_PASSWORD env var if not provided.")

@mcp.tool(name="hn_login", annotations={"destructiveHint": False, "readOnlyHint": False})
async def hn_login(params: LoginInput) -> str:
    """Login to Hacker News. Persists session cookies to disk so you stay logged in across restarts."""
    username = params.username or HN_USERNAME
    password = params.password or HN_PASSWORD
    if not username or not password:
        return "Error: No credentials. Set HN_USERNAME/HN_PASSWORD env vars or pass them as parameters."
    success, msg = await hn_do_login(username, password)
    return msg


class SubmitInput(BaseModel):
    title: str = Field(..., description="Title of the submission (max ~80 chars for best display)")
    url: Optional[str] = Field(None, description="URL to submit. Leave empty for text/Ask HN posts.")
    text: Optional[str] = Field(None, description="Text body for Ask HN / text posts. Ignored if url is provided.")


@mcp.tool(name="hn_submit", annotations={"destructiveHint": True, "readOnlyHint": False})
async def hn_submit(params: SubmitInput) -> str:
    """Submit a story to Hacker News. Requires login first.
    For link posts: provide title + url.
    For Ask HN / text posts: provide title + text (no url)."""
    client = await get_client()

    # Auto-login if we have env credentials and no session
    if HN_USERNAME and HN_PASSWORD:
        fnid = await hn_get_fnid()
        if fnid is None:
            success, msg = await hn_do_login(HN_USERNAME, HN_PASSWORD)
            if not success:
                return msg
            fnid = await hn_get_fnid()

    if not fnid:
        fnid = await hn_get_fnid()
    if not fnid:
        return "Error: Could not get CSRF token. Are you logged in? Run hn_login first."

    # HN needs a small delay between fetching the form and submitting
    await asyncio.sleep(2)

    data = {"title": params.title, "fnid": fnid}
    if params.url:
        data["url"] = params.url
    elif params.text:
        data["text"] = params.text

    resp = await client.post(f"{BASE_URL}/r", data=data)
    save_cookies(client)

    # Check result
    if "already been submitted" in resp.text:
        return f"This URL was already submitted. Check: {BASE_URL}/from?site={params.url}"
    if resp.status_code in (200, 301, 302) and ("newest" in str(resp.url) or "item" in str(resp.url)):
        return f"✔ Submitted successfully: '{params.title}'\nCheck your submissions: {BASE_URL}/submitted?id={HN_USERNAME}"
    if "unknown" in resp.text.lower() or "expired" in resp.text.lower():
        return "Error: FNID expired. Try again (the token refreshes each time)."
    return f"Submission sent. Status: {resp.status_code}. Check: {BASE_URL}/submitted?id={HN_USERNAME}"


class CommentInput(BaseModel):
    item_id: str = Field(..., description="HN item ID to comment on (the number in the URL)")
    text: str = Field(..., description="Comment text. Supports basic HN formatting (blank lines for paragraphs, *italic*, links auto-detected).")

@mcp.tool(name="hn_comment", annotations={"destructiveHint": True, "readOnlyHint": False})
async def hn_comment(params: CommentInput) -> str:
    """Post a comment on a Hacker News story or reply to a comment. Requires login."""
    client = await get_client()

    # Auto-login
    if HN_USERNAME and HN_PASSWORD:
        hmac = await hn_get_hmac(params.item_id)
        if hmac is None:
            await hn_do_login(HN_USERNAME, HN_PASSWORD)
            hmac = await hn_get_hmac(params.item_id)

    if not hmac:
        hmac = await hn_get_hmac(params.item_id)
    if not hmac:
        return "Error: Could not get comment token. Are you logged in? Run hn_login first."

    await asyncio.sleep(2)

    resp = await client.post(
        f"{BASE_URL}/comment",
        data={
            "parent": params.item_id,
            "hmac": hmac,
            "text": params.text,
        },
    )
    save_cookies(client)

    if resp.status_code in (200, 301, 302):
        return f"✔ Comment posted on item {params.item_id}.\nView: {BASE_URL}/item?id={params.item_id}"
    return f"Comment may have failed. Status: {resp.status_code}. Check: {BASE_URL}/item?id={params.item_id}"


class MySubmissionsInput(BaseModel):
    username: Optional[str] = Field(None, description="HN username. Defaults to logged-in user.")

@mcp.tool(name="hn_my_submissions", annotations={"readOnlyHint": True})
async def hn_my_submissions(params: MySubmissionsInput) -> str:
    """Get your recent HN submissions with their scores and comment counts."""
    username = params.username or HN_USERNAME
    if not username:
        return "Error: No username. Set HN_USERNAME or pass it as parameter."

    # Use the Algolia API for reading (it's fast and JSON)
    async with httpx.AsyncClient() as c:
        resp = await c.get(
            f"https://hn.algolia.com/api/v1/search?tags=author_{username}&hitsPerPage=10"
        )
        data = resp.json()
        hits = data.get("hits", [])

    if not hits:
        return f"No submissions found for {username}."

    lines = [f"Recent submissions by {username}:\n"]
    for h in hits:
        title = h.get("title", h.get("story_title", ""))
        points = h.get("points", 0)
        comments = h.get("num_comments", 0)
        oid = h.get("objectID", "")
        created = h.get("created_at", "")[:10]
        url = h.get("url", "")
        lines.append(f"  [{points}↑ {comments}💬] {title}")
        lines.append(f"    HN: {BASE_URL}/item?id={oid}  ({created})")
        if url:
            lines.append(f"    URL: {url}")
        lines.append("")
    return "\n".join(lines)


class SearchInput(BaseModel):
    query: str = Field(..., description="Search query")
    limit: int = Field(5, description="Number of results (max 20)")

@mcp.tool(name="hn_search", annotations={"readOnlyHint": True})
async def hn_search(params: SearchInput) -> str:
    """Search Hacker News stories via Algolia."""
    async with httpx.AsyncClient() as c:
        resp = await c.get(
            f"https://hn.algolia.com/api/v1/search",
            params={"query": params.query, "hitsPerPage": min(params.limit, 20)},
        )
        data = resp.json()
        hits = data.get("hits", [])

    if not hits:
        return f"No results for '{params.query}'."

    lines = [f"Search results for '{params.query}':\n"]
    for h in hits:
        title = h.get("title", "")
        points = h.get("points", 0)
        comments = h.get("num_comments", 0)
        oid = h.get("objectID", "")
        lines.append(f"  [{points}↑ {comments}💬] {title}")
        lines.append(f"    {BASE_URL}/item?id={oid}")
    return "\n".join(lines)


# ── Entry point ──────────────────────────────────────────────────────
if __name__ == "__main__":
    mcp.run(transport="stdio")
