"""
HN Karma Builder — Daily digest of threads where your expertise adds value.

Searches HN for recent discussions matching your skills, finds threads
with high visibility potential (few comments, rising), and drafts
comment suggestions you can review and post yourself.

Usage:
  python3 hn_karma_builder.py              # Run once, print suggestions
  python3 hn_karma_builder.py --json       # Output as JSON (for automation)

Scheduled task (Cowork or cron):
  Every morning at 9am: python3 /path/to/hn_karma_builder.py
"""

import json
import sys
import httpx
from datetime import datetime, timezone

# ── Your expertise profile ──────────────────────────────────────────
# Edit these to match your actual skills. More specific = better matches.
EXPERTISE = {
    "topics": [
        "MCP servers",
        "Model Context Protocol",
        "AI agent skills",
        "Claude Code",
        "supply chain security",
        "npm security",
        "AWS Chime SDK",
        "Spring Boot microservices",
        "distributed systems",
        "Azure DevOps",
        "coffee shop business",
        "Ukraine tech",
        "open source",
        "AI coding assistants",
        "Cursor",
        "Windsurf",
        "developer tools",
    ],
    "search_queries": [
        "MCP server",
        "Claude Code",
        "AI agent",
        "npm supply chain",
        "postinstall attack",
        "Spring Boot",
        "AWS Chime",
        "developer tools AI",
        "open source security",
        "AI coding assistant",
        "cursor IDE",
    ],
    "hn_username": "ZLStas",
}

# ── HN Algolia API ──────────────────────────────────────────────────
ALGOLIA_API = "https://hn.algolia.com/api/v1"
HN_BASE = "https://news.ycombinator.com"


def search_hn(query: str, limit: int = 5) -> list[dict]:
    """Search HN stories from last 48 hours, sorted by date."""
    now = int(datetime.now(timezone.utc).timestamp())
    two_days_ago = now - 48 * 3600
    params = {
        "query": query,
        "tags": "story",
        "numericFilters": f"created_at_i>{two_days_ago}",
        "hitsPerPage": limit,
    }
    resp = httpx.get(f"{ALGOLIA_API}/search_by_date", params=params, timeout=10)
    return resp.json().get("hits", [])


def get_story_comments(story_id: str) -> list[dict]:
    """Get comments for a story."""
    params = {
        "tags": f"comment,story_{story_id}",
        "hitsPerPage": 30,
    }
    resp = httpx.get(f"{ALGOLIA_API}/search", params=params, timeout=10)
    return resp.json().get("hits", [])


def score_opportunity(story: dict) -> dict:
    """Score a story for comment opportunity.
    
    High score = good opportunity to comment:
    - Few comments (room for your voice)
    - Some points (visibility, but not too many = not buried)
    - Recent (still active)
    - Ask HN / Show HN (community expects comments)
    """
    title = story.get("title", "").lower()
    points = story.get("points", 0) or 0
    comments = story.get("num_comments", 0) or 0
    created = story.get("created_at_i", 0)
    now = int(datetime.now(timezone.utc).timestamp())
    hours_old = (now - created) / 3600

    score = 0
    reasons = []

    # Sweet spot: some traction but not too old
    if 2 <= points <= 50:
        score += 20
        reasons.append(f"{points} points — rising but not saturated")
    elif points > 50:
        score += 10
        reasons.append(f"{points} points — high visibility")

    # Few comments = your voice matters more
    if comments <= 3:
        score += 30
        reasons.append(f"only {comments} comments — early mover advantage")
    elif comments <= 10:
        score += 15
        reasons.append(f"{comments} comments — still room")

    # Recency bonus
    if hours_old < 6:
        score += 25
        reasons.append(f"{hours_old:.0f}h old — very fresh")
    elif hours_old < 12:
        score += 15
        reasons.append(f"{hours_old:.0f}h old — still active")

    # Ask HN / Show HN bonus (community expects engagement)
    if title.startswith("ask hn"):
        score += 20
        reasons.append("Ask HN — community expects helpful answers")
    elif title.startswith("show hn"):
        score += 15
        reasons.append("Show HN — feedback is valued")

    return {
        "story_id": story.get("objectID"),
        "title": story.get("title"),
        "url": story.get("url", ""),
        "hn_url": f"{HN_BASE}/item?id={story.get('objectID')}",
        "points": points,
        "comments": comments,
        "hours_old": round(hours_old, 1),
        "score": score,
        "reasons": reasons,
        "author": story.get("author", ""),
    }


def suggest_angle(story: dict) -> str:
    """Suggest a comment angle based on the story topic and your expertise."""
    title = (story.get("title") or "").lower()
    suggestions = []

    if any(k in title for k in ["mcp", "model context protocol"]):
        suggestions.append("Share your experience building hn-mcp (write MCP for HN). Mention practical challenges with auth/CSRF tokens.")
    if any(k in title for k in ["supply chain", "npm", "axios", "malware", "trojan"]):
        suggestions.append("Share your dispatch scanner — whole-laptop scan vs per-project. Mention the false positive trap (version 1.14.1 matching unrelated packages).")
    if any(k in title for k in ["claude", "cursor", "windsurf", "ai cod", "copilot"]):
        suggestions.append("Share experience with AI agent skills — structured expertise files that improve AI code review. Practical, not theoretical.")
    if any(k in title for k in ["spring boot", "microservice", "java"]):
        suggestions.append("Share production experience from Philips healthcare platform — real distributed systems patterns, not textbook answers.")
    if any(k in title for k in ["aws", "chime", "webrtc", "video"]):
        suggestions.append("Share AWS Chime SDK experience — meeting creation, attendee management, EventBridge integration. Rare expertise.")
    if any(k in title for k in ["open source", "github", "maintainer"]):
        suggestions.append("Share booklib-ai growth story — GitHub traffic patterns, referral sources (claude.ai, chatgpt.com), community building.")
    if any(k in title for k in ["ukraine", "remote", "eastern europe"]):
        suggestions.append("Share perspective as tech lead in Lviv — real on-the-ground experience.")
    if any(k in title for k in ["ask hn", "developer tool", "dev tool"]):
        suggestions.append("Answer from practical experience. HN rewards specific, detailed answers with real examples over generic advice.")
    if any(k in title for k in ["security", "vulnerability", "cve"]):
        suggestions.append("Reference the axios dispatch — practical incident response approach. Tools > theory.")

    if not suggestions:
        suggestions.append("Share a specific technical insight from your experience. HN values concrete details over opinions.")

    return " | ".join(suggestions[:2])


def find_opportunities() -> list[dict]:
    """Find and score comment opportunities across all expertise areas."""
    seen_ids = set()
    all_opportunities = []

    for query in EXPERTISE["search_queries"]:
        try:
            stories = search_hn(query, limit=5)
        except Exception:
            continue

        for story in stories:
            sid = story.get("objectID")
            if sid in seen_ids:
                continue
            seen_ids.add(sid)

            # Skip your own posts
            if story.get("author") == EXPERTISE["hn_username"]:
                continue

            scored = score_opportunity(story)
            scored["angle"] = suggest_angle(story)
            scored["matched_query"] = query
            all_opportunities.append(scored)

    # Sort by score descending
    all_opportunities.sort(key=lambda x: x["score"], reverse=True)
    return all_opportunities[:10]  # Top 10


def print_digest(opportunities: list[dict]):
    """Print a human-readable daily digest."""
    print("\n" + "=" * 70)
    print("  HN KARMA BUILDER — Daily Comment Opportunities")
    print(f"  {datetime.now().strftime('%Y-%m-%d %H:%M')} · {len(opportunities)} threads found")
    print("=" * 70)

    for i, opp in enumerate(opportunities, 1):
        print(f"\n{'─' * 70}")
        print(f"  #{i}  [{opp['score']} pts]  {opp['title']}")
        print(f"  {opp['hn_url']}")
        print(f"  {opp['points']}↑ {opp['comments']}💬 · {opp['hours_old']}h old · matched: '{opp['matched_query']}'")
        print(f"  Why: {', '.join(opp['reasons'])}")
        print(f"  💡 Angle: {opp['angle']}")

    print(f"\n{'=' * 70}")
    print("  Review each thread. Comment where you have genuine expertise.")
    print("  HN tip: be specific, share real experience, avoid self-promotion.")
    print("=" * 70 + "\n")


def main():
    as_json = "--json" in sys.argv
    opportunities = find_opportunities()

    if as_json:
        print(json.dumps(opportunities, indent=2))
    else:
        print_digest(opportunities)


if __name__ == "__main__":
    main()
