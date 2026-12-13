"""The Watcher answers in the question's language, also when a Hebrew question is full of English terms."""
from app.engine.reasoning import AGENT_PROMPT, _language


def test_hebrew_question_with_english_terms_gets_hebrew():
    assert _language("למה BGP neighbor 10.0.0.1 ב-leaf-101 לא עולה?") == "Hebrew"
    assert _language("הבעיה ב-BGP session בין leaf-101 ל-spine-201 היא MTU mismatch?") == "Hebrew"
    assert _language("מה מצב ה-fabric?") == "Hebrew"


def test_english_stays_english():
    assert _language("Is EPG_web healthy on DC1?") == "English"
    assert _language("What does the doc נוהל שינויים say about rollback windows?") == "English"
    assert _language("show `ip route vrf prod`") == "English"
    assert _language("") == "English"


def test_prompt_keeps_verdict_label_and_backticks():
    p = AGENT_PROMPT.format(now="", tz="", environment="", situation="", skills="", language="Hebrew")
    assert "Answer in Hebrew, headings included" in p
    assert "**Verdict:**" in p and "backticks" in p
