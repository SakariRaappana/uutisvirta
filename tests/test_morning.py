from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from uutisvirta import briefing, fetcher, generator, homepage, publisher

DAY = date(2026, 12, 10)
CONFIGS = [{"name": "Työ", "slug": briefing.WORK_STREAM}, {"name": "Politiikka", "slug": "politiikka"}]


def story(title, **changes):
    return {"title": title, "summary": f"Tietoa aiheesta {title}",
            "source_name": "Lähde", "source_url": f"https://example.org/{title}",
            "score": 80, "event_key": title, **changes}


def manifest(root, slug, items, day=DAY, field="briefing_items"):
    folder = root / slug
    folder.mkdir(exist_ok=True)
    (folder / f"{day}.json").write_text(json.dumps({field: items}))


class Reader:
    def __init__(self):
        self.writes = self.reads = 0

    def complete(self, prompt, material, **kwargs):
        self.writes += 1
        topics = [{"index": n, "speech": "Päivän aihe on " + item["title"] + "."}
                  for n, item in enumerate(json.loads(material)["uutiset"][:briefing.MAX_TOPICS])]
        return SimpleNamespace(content=json.dumps({"topics": topics}))

    def synthesize(self, text, *, audio_format):
        assert audio_format == "mp3"
        self.reads += 1
        return b"fixture audio"


def latest(root):
    return json.loads((root / "aamu/latest.json").read_text())


def test_complete_rerun_and_quiet_day(tmp_path, monkeypatch):
    client = Reader()
    monkeypatch.setattr(briefing.llm, "get_client", lambda: client)
    manifest(tmp_path, briefing.WORK_STREAM, [story("Foundry")])
    manifest(tmp_path, "politiikka", [story("Foundry"), story("Vaalit")])
    briefing.build(CONFIGS, tmp_path, DAY)
    episode = latest(tmp_path)
    assert [t["title"] for t in episode["topics"]] == ["Foundry", "Vaalit"]
    folder = tmp_path / "aamu"
    assert (folder / episode["audio"]).read_bytes() == b"fixture audio"
    assert episode["transcript"] == "Päivän aihe on Foundry.\n\nPäivän aihe on Vaalit."
    assert "Kopioi katsaus" in (folder / f"{DAY}.html").read_text()
    assert "<audio" not in (folder / f"{DAY}.html").read_text()
    assert episode["audio"] in (folder / "index.html").read_text()
    briefing.build(CONFIGS, tmp_path, DAY)
    assert (client.writes, client.reads) == (1, 1)

    briefing.build(CONFIGS, tmp_path, DAY, generated=[])
    assert latest(tmp_path) == episode

    tomorrow = DAY + timedelta(days=1)
    manifest(tmp_path, briefing.WORK_STREAM, [story("Foundry")], tomorrow)
    briefing.build(CONFIGS, tmp_path, tomorrow)
    assert latest(tmp_path) == episode
    assert not (folder / f"{tomorrow}.html").exists()
    homepage.build_homepage(CONFIGS, tmp_path, tomorrow)
    assert f'aamu/{episode["audio"]}' in (tmp_path / "index.html").read_text()


def test_audio_failure_and_retry_with_legacy_manifest(tmp_path, monkeypatch):
    client = Reader()
    monkeypatch.setattr(briefing.llm, "get_client", lambda: client)
    manifest(tmp_path, "politiikka", [story("Uutinen")], field="homepage_candidates")
    def fail(_text, *, audio_format):
        raise RuntimeError("speech service unavailable")
    with monkeypatch.context() as scoped:
        scoped.setattr(client, "synthesize", fail)
        briefing.build(CONFIGS, tmp_path, DAY)
    assert latest(tmp_path)["audio"] is None
    assert latest(tmp_path)["transcript"]
    homepage.build_homepage(CONFIGS, tmp_path, DAY)
    assert "<audio" not in (tmp_path / "index.html").read_text()
    assert f"aamu/{DAY}.html" in (tmp_path / "index.html").read_text()
    briefing.build(CONFIGS, tmp_path, DAY)
    assert latest(tmp_path)["audio"] and client.writes == 1


def test_empty_first_day_needs_no_client(tmp_path, monkeypatch):
    monkeypatch.setattr(briefing.llm, "get_client", lambda: pytest.fail("unexpected model call"))
    briefing.build(CONFIGS, tmp_path, DAY)
    assert latest(tmp_path)["topics"] == []
    assert not (tmp_path / f"aamu/{DAY}.html").exists()


def page(html):
    result = publisher.Page()
    result.feed(html)
    return result


def test_engineering_index_dates_and_links(monkeypatch):
    base = "https://www.anthropic.com/engineering"
    now = datetime.now(timezone.utc)
    pages = {base: page(''.join(f'<a href="{href}">Article</a>' for href in [
        "/research/skills", "/research/skills#section", "/engineering/outdated",
        "/engineering/undated", "https://example.org/engineering/unrelated",
    ]))}
    for slug, published in [("skills", now), ("outdated", now - timedelta(days=4)), ("undated", None)]:
        meta = f'<meta property="article:published_time" content="{published.isoformat()}">' if published else ""
        section = "research" if slug == "skills" else "engineering"
        pages[f"https://www.anthropic.com/{section}/{slug}"] = page(f'<meta property="og:title" content="{slug}">{meta}<p>'
                                       + "Substantial engineering detail. " * 8 + "</p>")
    monkeypatch.setattr(publisher, "read_page", pages.__getitem__)
    result = fetcher._fetch_rss({"kind": "engineering_index", "name": "Anthropic", "url": base},
                                now - timedelta(hours=26), 20)
    assert [i.title for i in result] == ["skills"]
    assert len(result[0].summary) >= 150


def test_priority_survives_busy_day_and_short_intro(monkeypatch):
    now = datetime.now(timezone.utc)
    sources = [{"name": "news"}, {"name": "foundry", "priority": True},
               {"name": "anthropic", "priority": True}]
    def fetch_source(source, cutoff, limit):
        name = source["name"]
        return [fetcher.NewsItem(f"{name}-{i}", f"https://example.org/{name}/{i}",
                                 "x" * 155 if name == "news" else "Teaser",
                                 now if name == "news" else now - timedelta(hours=10), name, "rss")
                for i in range(35 if name == "news" else 4)]
    monkeypatch.setattr(fetcher, "_fetch_rss", fetch_source)
    monkeypatch.setattr(publisher, "read_page", lambda url: page("<p>" + "Lähteen oma ingressi. " * 12 + "</p>"))
    result = fetcher.fetch({"rss_sources": sources})
    assert len(result) == 30
    for name in ("foundry", "anthropic"):
        assert sum(i.source_name == name for i in result) == 2

def test_news_rich_episode_keeps_more_than_four_distinct_stories(tmp_path, monkeypatch):
    client = Reader()
    monkeypatch.setattr(briefing.llm, "get_client", lambda: client)
    manifest(tmp_path, briefing.WORK_STREAM, [
        story("Asiakasdata", score=77), story("Azure-analyysi"), story("Agenttiturva"),
    ])
    manifest(tmp_path, "politiikka", [
        story("Asiakasdata", score=93), story("Vaalit"), story("Energia"), story("Liikenne"),
    ])
    briefing.build(CONFIGS, tmp_path, DAY)
    episode = latest(tmp_path)
    assert len(episode["topics"]) == 6
    customer_news = [item for item in episode["topics"] if item["title"] == "Asiakasdata"]
    assert customer_news[0]["stream"] == briefing.WORK_STREAM
    assert len(customer_news) == 1
    assert episode["topics"][0]["stream"] == briefing.WORK_STREAM
    assert (tmp_path / "aamu" / episode["audio"]).is_file()


def test_professional_editorial_rule_is_scoped():
    root = Path(__file__).resolve().parents[1]
    work = yaml.safe_load((root / "streams/datascience-konsultointi.yaml").read_text())
    politics = yaml.safe_load((root / "streams/politiikka.yaml").read_text())
    work_prompt = generator.build_classify_system_prompt(work)
    general_prompt = generator.build_classify_system_prompt(politics)
    assert "ei tarvitse olla poikkeuksellinen" in work_prompt
    assert "Tämä on poikkeuksellinen uutinen" in general_prompt
    assert "Document Intelligence" in work_prompt
    assert "petostorjunnassa" in work_prompt
    assert "virallinen säädösehdotus" in work_prompt
    assert "puolustavat suunnittelumallit" in work_prompt
    assert any("agentic AI" in q for q in work["keyword_searches"])
    assert not any("prompt injection" in q.lower() for q in work["keyword_searches"])


def test_fourth_professional_main_story_can_reach_homepage():
    now = datetime.now(timezone.utc)
    items = [fetcher.NewsItem(name, f"https://example.org/{idx}", "Tiivistelmä", now, "Lähde", "rss")
             for idx, name in enumerate(("Azure", "Petostorjunta", "Agenttiturva", "EU:n asiakasdata"))]
    raw = [{"index": idx, "category": "tärkea", "relevance": 5,
            "homepage_eligible": True, "homepage_score": 80, "keep_days": 2}
           for idx, _item in enumerate(items)]
    normal = generator._apply_scoring(raw, items)
    professional = generator._apply_scoring(raw, items, max_important=4)
    assert normal[items[-1].url] == "lyhyt"
    assert professional[items[-1].url] == "tärkea"
    assert len(generator._extract_homepage_candidates(raw, items, professional)) == 4


def test_digest_writer_includes_short_mention_with_summary():
    summary = "x" * 200 + "DO_NOT_INCLUDE"
    item = fetcher.NewsItem("Lyhyt uutinen", "https://example.org/short", summary,
                            datetime.now(timezone.utc), "Lähde", "rss")

    prompt = generator.build_user_prompt([], [item], DAY)

    assert "Lyhyt uutinen" in prompt
    assert "x" * 200 in prompt
    assert "DO_NOT_INCLUDE" not in prompt
    assert "DO_NOT_INCLUDE" in generator.build_classify_user_prompt([item], 500)
