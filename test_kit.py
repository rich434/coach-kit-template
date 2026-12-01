"""Checks for the coach kit. Run: python test_kit.py"""
import json
import os
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).parent


def py(code, **env):
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         env={**os.environ, "COACH_LINK_SECRET": "x" * 20, **env})
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def test_every_campaign_loads():
    for f in (ROOT / "campaigns").glob("*.json"):
        if f.name.startswith("_"):
            tmp = ROOT / "campaigns" / "zz_example_test.json"
            tmp.write_text(f.read_text())
            try:
                got = py("from scorecard import config as c; print(c.team_role(c.COACHES[0]), sorted(c.team_categories(c.COACHES[0])))",
                         CAMPAIGN="zz_example_test")
            finally:
                tmp.unlink()
            if f.name == "_example.json":
                assert got == "alex's creators [\"Alex's Creators\", \"Alex's Trial\"]", got
        else:
            py("from scorecard import config as c; assert c.COACHES and c.CREATOR_GUILD_NAME", CAMPAIGN=f.stem)


def _with(example, fn):
    tmp = ROOT / "campaigns" / "zz_test.json"
    tmp.write_text((ROOT / "campaigns" / example).read_text())
    try:
        return fn("zz_test")
    finally:
        tmp.unlink()


def test_staff_server_example_patterns():
    got = _with("_example_staff_server.json", lambda camp: json.loads(py(
        "import json; from scorecard import config as c; print(json.dumps([c.team_role(c.COACHES[0]), "
        "sorted(c.team_categories(c.COACHES[0])), c.automations_name(c.COACHES[0]), c.REPLY_HOURS]))", CAMPAIGN=camp)))
    assert got == ["brand-sam", ["Example Brand (Sam's Team - Trial)", "Example Brand (Sam's Team)"],
                   "sam-example-automations", 15], got


def test_links_are_per_coach_and_per_campaign():
    def run(camp):
        k1, k2 = py("from scorecard.links import coach_key; print(coach_key('alex'), coach_key('sam'))", CAMPAIGN=camp).split()
        assert k1 != k2 and len(k1) == 24
        out = subprocess.run([sys.executable, "-c", "from scorecard.links import coach_key; coach_key('alex')"], cwd=ROOT,
                             capture_output=True, text=True, env={**os.environ, "CAMPAIGN": camp, "COACH_LINK_SECRET": "short"})
        assert out.returncode != 0          # a weak secret is refused
    _with("_example.json", run)


def test_no_write_calls_to_discord_or_launchpoint():
    """The kit must never kick, change roles/channels/threads or write to LaunchPoint."""
    bad = re.compile(r'"(POST|PUT|PATCH|DELETE)"|method=|/bans|/roles/|\.kick\(|\.ban\(|add_roles|remove_roles|'
                     r'pay-structure|\.edit\(|\.delete\(\)')
    hits = [f"{p}:{i}" for p in ROOT.rglob("*.py") if ".venv" not in p.parts and p.name not in ("test_kit.py", "db.py")   # db.py: SQL on its own tables only
            for i, line in enumerate(p.read_text().splitlines(), 1) if bad.search(line)]
    assert not hits, hits


def test_no_admin_view_in_dashboard():
    s = (ROOT / "dashboard.py").read_text()
    for word in ("DASHBOARD_KEY", "IS_ADMIN", "qcl", "draft", "TEAM"):
        assert word not in s, word


def test_inbox_rules():
    got = _with("_example.json", lambda camp: py("""
from scorecard import coach_live as c
m = lambda t: {"content": t, "attachments": []}
print(c.asks([m("i'll push out more ai larp")], "9"), c.asks([m("can i get a new code")], "9"),
      c.asks([m("<@9> done first step")], "9"), c.asks([m("x" * 160)], "9"),
      bool(c.ACK_RE.match("ok thanks 🔥")), c.readable("<@9> hi <@5>", {"5": "Ann"}, "9"))
""", CAMPAIGN=camp))
    assert got == "False True True True True @you hi @Ann", got


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
