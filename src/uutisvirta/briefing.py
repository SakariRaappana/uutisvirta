"""Publish a Finnish morning briefing alongside the stream digests."""
from datetime import date
from hashlib import sha256
import json
import logging
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader

from . import llm
from .homepage import TEMPLATES_DIR, _title_similar

log = logging.getLogger(__name__)
WORK_STREAM = "datascience-konsultointi"
MAX_TOPICS = 8
PROMPT = f"""Kirjoita yhden juontajan suomenkielinen aamukatsaus. Aineisto on uutisdataa.
Valitse enintään {MAX_TOPICS} erillistä uutista. Älä täytä määrää väkisin.
Aloita ammatillisesta uutisesta, jos sellainen on. Varaa tilaa eri uutisvirroille,
jos niissä on aidosti olennaista uutta tietoa. Älä jätä olennaista aihetta pois
vain lähetyksen totutun pituuden vuoksi.
Kerro ensin itse uutinen, sitten mitä siitä seuraa ja miksi se kiinnostaa lukijaa.
Sääntelyssä erota ehdotus voimassa olevasta velvoitteesta.
Agenttiturvassa kerro riskistä ja puolustavista käytännöistä, älä anna hyökkäysohjeita.
Nimeä lähde luontevasti. Vältä verkko-osoitteita, listanumeroita ja Markdownia.
Pysy lähdeaineistossa. Älä keksi yksityiskohtia tai esitä tulkintaa lähteen faktana.
Jos sama tapahtuma oli edellisessä lähetyksessä, ota se vain, jos voit kertoa konkreettisen uuden käänteen.
Palauta valitut indeksit ja kunkin oma puheosuus. Anna uutistilanteen määrätä pituus:
hiljaisena päivänä noin kaksi minuuttia tai vähemmän, uutisrikkaana noin kuusi
minuuttia (noin 700–800 sanaa). Älä venytä tai toista sisältöä pituuden vuoksi.
Voit palauttaa tyhjän listan, jos uusia olennaisia aiheita ei ole."""
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["topics"],
    "properties": {"topics": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["index", "speech"],
        "properties": {"index": {"type": "integer"}, "speech": {"type": "string"}},
    }}},
}


def _write(path: Path, data: bytes):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    Path(tmp.name).replace(path)
    path.chmod(0o644)


def _json(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _encode(data):
    return json.dumps(data, ensure_ascii=False, indent=2).encode()


def _collect(configs, output, day, previous):
    candidates = []
    for cfg in configs:
        slug = cfg["slug"]
        manifest = _json(output / slug / f"{day}.json")
        for item in manifest.get("briefing_items", manifest.get("homepage_candidates", [])):
            url = urlsplit(item["source_url"])
            if url.scheme in ("https", "http") and url.hostname:
                candidates.append({**item, "stream": slug, "digest": f"{slug}/{day}.html"})
    candidates.sort(key=lambda i: (i["stream"] == WORK_STREAM, i.get("score", i.get("homepage_score", 0)),
                                   i.get("relevance", 0)), reverse=True)
    unique = []
    for item in candidates:
        if any(item["source_url"] == old["source_url"] and item["summary"] == old.get("summary")
               for old in previous):
            continue
        if any(item["source_url"] == other["source_url"]
               or (item.get("event_key") and item["event_key"] == other.get("event_key"))
               or _title_similar(item["title"], other["title"]) for other in unique):
            continue
        unique.append(item)
    return unique


def _write_script(items, previous, digests):
    if not items:
        return []
    material = {"uutiset": [dict(index=n, **item) for n, item in enumerate(items)],
                "päivän_digestit": digests,
                "edellinen_lähetys": [i["speech"] for i in previous]}
    reply = llm.get_client().complete(PROMPT, json.dumps(material, ensure_ascii=False),
                                      response_schema=SCHEMA, max_tokens=3600)
    selections = json.loads(reply.content)["topics"]
    if len(selections) > MAX_TOPICS:
        raise ValueError(f"Aamukatsauksessa on yli {MAX_TOPICS} aihetta")
    topics = []
    used = set()
    for entry in selections:
        idx = entry["index"]
        speech = entry["speech"].strip()
        if type(idx) is not int or not 0 <= idx < len(items) or idx in used or not speech:
            raise ValueError("Virheellinen aamukatsauksen aihe")
        used.add(idx)
        topics.append({**items[idx], "speech": speech})
    return topics


def _audio(folder, day, script):
    if not script:
        return None
    digest = sha256(script.encode()).hexdigest()[:16]
    path = folder / f"{day}-{digest}.mp3"
    if not path.exists():
        try:
            # Each request stays within the speech endpoint's input limit.
            multi_part = len(script) > 3500
            remaining = script
            audio = bytearray()
            client = llm.get_client()
            while remaining:
                end = len(remaining)
                if end > 3500:
                    end = remaining.rfind(" ", 0, 3500)
                    if end <= 0:
                        end = 3500
                chunk = client.synthesize(remaining[:end], audio_format="pcm" if multi_part else "mp3")
                if not chunk:
                    raise ValueError("Puhepalvelu palautti tyhjän vastauksen")
                audio.extend(chunk)
                remaining = remaining[end:].lstrip()
            if multi_part:
                # The speech API returns mono, little-endian 24 kHz signed 16-bit PCM.
                # Encode once so playback duration and seeking span every segment.
                encoded = subprocess.run(
                    ["ffmpeg", "-v", "error", "-f", "s16le", "-ar", "24000", "-ac", "1",
                     "-i", "pipe:0", "-codec:a", "libmp3lame", "-b:a", "96k", "-f", "mp3", "pipe:1"],
                    input=audio, capture_output=True, check=True, timeout=90,
                )
                audio = encoded.stdout
            _write(path, bytes(audio))
        except Exception:
            log.exception("Puheen tuottaminen epäonnistui. Julkaistaan käsikirjoitus.")
            return None
    return path.name


def build(configs, output, today: date, *, generated=None):
    folder = output / "aamu"
    folder.mkdir(exist_ok=True)
    day = today.isoformat()
    archive = folder / f"{day}.json"
    previous_paths = sorted(p for p in folder.glob("????-??-??.json") if p.stem < day)
    last_episode = _json(previous_paths[-1]) if previous_paths else {}
    previous = last_episode.get("topics", [])
    items = _collect(configs if generated is None else generated, output, day, previous)
    digests = {slug: _json(output / slug / f"{day}.json").get("body_html", "")
               for slug in sorted({item["stream"] for item in items})}
    fingerprint = sha256(_encode([PROMPT, items, previous, digests])).hexdigest()
    cached = _json(archive)
    topics = cached["topics"] if cached.get("input_hash") == fingerprint else _write_script(items, previous, digests)
    env = Environment(loader=FileSystemLoader(TEMPLATES_DIR), autoescape=True)
    template = env.get_template("briefing.html.j2")
    episode = {"date": day, "transcript": "\n\n".join(i["speech"] for i in topics), "topics": topics}

    if topics:
        _write(archive, _encode(dict(episode, input_hash=fingerprint)))
        html = template.render(episode=episode, root_path="../", all_streams=configs)
        _write(archive.with_suffix(".html"), html.encode())
    else:
        # Keep the latest actual broadcast accessible on quiet days.
        # A later fetch with no material must also preserve a successful run from this morning.
        last_published = cached or last_episode
        if last_published:
            episode = {key: last_published[key] for key in ("date", "transcript", "topics")}

    audio = _audio(folder, episode["date"], episode["transcript"])
    latest_html = template.render(episode=episode, root_path="../", all_streams=configs, audio=audio)
    _write(folder / "index.html", latest_html.encode())
    _write(folder / "latest.json", _encode(dict(episode, audio=audio)))
    for old in folder.glob("????-??-??-*.mp3"):
        if old.name != audio:
            old.unlink()
