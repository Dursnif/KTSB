"""DT05 (README check s07): the onboarding's «external LLM server» step only points the Ollama roles at another
address (router_media.api_put_ollama_source). Its texts must say so — never promise vLLM, LM Studio, an OpenAI API or a
cloud API, which this step does not set up (those are set per role under Settings → LLM)."""

import json
from pathlib import Path

import pytest

LOC = Path(__file__).resolve().parent.parent / "frontend" / "src" / "locales"


@pytest.mark.parametrize("lang", ["nb", "en", "de"])
def test_the_external_step_promises_only_what_it_does(lang):
    llm = json.loads((LOC / f"{lang}.json").read_text(encoding="utf-8"))["onboarding"]["llm"]
    text = " ".join(llm[k] for k in ("external_label", "external_hint", "external_url_label", "external_url_hint"))
    assert "Ollama" in text
    for promise in ("LM Studio", "OpenAI", "Kompatibel", "Compatible"):
        assert promise not in text, promise
    assert "LLM" in llm["external_hint"]  # says where vLLM / a cloud API are set instead
