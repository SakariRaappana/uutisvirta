# Uutisvirta

Uutisvirta julkaisee suomenkieliset uutisdigestit ja kuunneltavan aamukatsauksen GitHub Pagesiin. Ammatillinen virta seuraa erityisesti Foundryn natiiveja prompt-agentteja, itse hostattuja MCP-palvelimia, Container Apps -käyttöliittymiä ja käytännön kokemuksia agenttien ja skillsien työnjaosta.

## Kuuntele aamukatsaus

Paina etusivun äänisoittimen toistopainiketta tai avaa sivuston `aamu/`. Viimeisimmän lähetyksen päiväys näkyy soittimen vieressä. Numeroiduista nostoista pääset alkuperäiseen lähteeseen ja päivän digestiin. **Kopioi katsaus** kopioi tekstin ja linkit esimerkiksi ChatGPT-keskustelua varten.

Katsauksen pituus joustaa uutistilanteen mukaan: hiljaisena aamuna noin kaksi minuuttia tai vähemmän, uutisrikkaana noin kuusi. Ammatillinen virta painottaa konkreettisia Azure AI -muutoksia, finanssialan AI-käyttöä, käytännön agenttiturvaa ja EU:n asiakasdataa koskevaa sääntelyä. Nämä voivat nousta pääuutisiksi ja puheeseen jo käytännön työvaikutuksen perusteella.

Hiljaisena päivänä edellinen lähetys säilyy omalla päiväyksellään. Uusimman katsauksen teksti ja lähteet löytyvät myös polusta `aamu/latest.json`. Sen `audio` on tiedostonimi suhteessa JSON-tiedostoon tai `null`, jos äänitettä ei ole. Nostojen `digest`-polut ovat suhteessa sivuston juureen. Aiemmat käsikirjoitukset löytyvät osoitteista `aamu/YYYY-MM-DD.html`.

## Kehitys

Projekti käyttää Python 3.11:tä ja uv:ta. Aja projektin juuressa:

```sh
uv sync --locked
uv run --locked pytest
uv run --locked uutisvirta --stream datascience-konsultointi --fetch-only
```

Aseta `OPENAI_API_KEY` ympäristöön tai paikalliseen `.env`-tiedostoon. Kaikkien virtojen ajo `uv run --locked uutisvirta` tuottaa uutiset, aamukatsauksen ja MP3-tiedoston oletuksena `output/`-hakemistoon. Yksittäisen virran ajolla voi kehittää digestiä erikseen. `--dry-run` näyttää promptit ilman mallikutsuja. Aamukatsauksen puhe syntyy mallilla `gpt-4o-mini-tts`. Yli 3 500 merkin käsikirjoituksissa FFmpeg yhdistää puheosuudet yhdeksi MP3-tiedostoksi. Puhesynteesin epäonnistuessa käsikirjoitus ja lähteet julkaistaan.

GitHub Actions käyttää nykyistä päivittäistä ajoa ja samaa OpenAI-avainta. Äänite sisältyy Pages-julkaisuun. Git-historiaan tallennetaan teksti ja lähteet. Pilviympäristössä Anthropic Engineeringin haku tarvitsee verkkoyhteyden kohteeseen `www.anthropic.com`.
