"""Host code for the tool `github.issues`, declared in src/tools.gmd."""
import json
import urllib.parse
import urllib.request


def run(repo, count):
    query = urllib.parse.urlencode({"q": f"repo:{repo} is:issue is:open", "sort": "created", "per_page": count})
    request = urllib.request.Request(f"https://api.github.com/search/issues?{query}",
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": "issue-digest"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return [item["title"] for item in json.load(response)["items"]]
