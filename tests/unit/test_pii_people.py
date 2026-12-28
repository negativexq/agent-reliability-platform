"""Names and addresses are masked where the data says that they are such, and wherever else the same payload
repeats them. Synthetic people only."""

import json
import time

import pytest
from agentrel_api.modules.judges.runner import JudgeTask, masked_task
from agentrel_api.modules.tracing.normalize import from_otlp_json, mask_pii, normalize_spans
from agentrel_api.modules.tracing.pii_policy import DEFAULT_POLICY, compile_policy
from agentrel_guardrails import people, pii
from agentrel_sdk.masking import mask_span, mask_value, pii_masker

POLICY = compile_policy({"types": ["person_name", "address"]})
N, A = "[PERSON_NAME]", "[ADDRESS]"


def masked(value):
    return mask_pii(value, policy=POLICY)


@pytest.mark.parametrize(
    "text, out",
    [
        ("Merhaba, benim adım Ayşe Yılmaz, siparişim gelmedi", f"Merhaba, benim adım {N}, siparişim gelmedi"),
        ("benim adım ayşe siparişim nerede", f"benim adım {N} siparişim nerede"),
        ("Ben Mehmet Öz. ORD-1", f"Ben {N}. ORD-1"),
        ("My name is John O'Brien and I moved", f"My name is {N} and I moved"),
        ("This is Anne-Marie Smith speaking", f"This is {N} speaking"),
        ("İyi Günler Ayşe Hanım, siparişiniz yolda", f"İyi Günler {N} Hanım, siparişiniz yolda"),
        ("Dear Mr. Smith, your order", f"Dear Mr. {N}, your order"),
        ("Hello Maria,\nthanks", f"Hello {N},\nthanks"),
        ("Merhaba Can, iadeniz tamam", f"Merhaba {N}, iadeniz tamam"),
        ("Recipient: Mei Li\nItem: Blue Jacket", f"Recipient: {N}\nItem: Blue Jacket"),
        ("Customer Mia Garcia wants a refund. Mia waits.", f"Customer {N} wants a refund. {N} waits."),
        # said once, repeated: with an ending, in capitals, without its marks
        (
            "Adım Ayşe Yılmaz. Ayşe'nin siparişi, AYSE YILMAZ adına, Ayşe Yılmazın",
            f"Adım {N}. {N}'nin siparişi, {N} adına, {N}",
        ),
        (
            "Adresim Atatürk Mah. 123. Sok. No: 5 Daire 4 34710 Kadıköy/İstanbul, bekliyorum",
            f"Adresim {A}, bekliyorum",
        ),
        ("atatürk mah. gül sok. no 5 d 3", A),
        ("Send to 742 Evergreen Terrace, Springfield, IL 62704 please", f"Send to {A} please"),
        ("221B Baker Street, London NW1 6XE", A),
        ("I live at 12 oak street now", f"I live at {A} now"),
        ("P.O. Box 1234 is mine", f"{A} is mine"),
    ],
)
def test_text_that_says_who_or_where(text, out):
    assert masked(text) == out


@pytest.mark.parametrize(
    "text",
    [
        "2. Adım Kurulum: önce anahtarı alın",
        "3. Adım Ödeme yöntemini seçin",
        "Customer: Priority Order",
        '{"product_name": "Blue Jacket", "email": "none"}',
        "Sayın Müşterimiz, iadeniz yapıldı",
        "Hi Support, I need help",
        "Dear Customer Service, hello",
        "I'm Sorry To Hear That",
        "Customer Success Manager",
        "Customer: Order Status",
        "Bağdat Caddesi çok güzel",
        "It took 5 days on the road and 2 more to refund",
        "ORD-1001 için 1500.00 TRY iade edildi, No: 5",
        "Can you mark this as done? Will do.",
        '{"product": {"name": "Blue Jacket"}, "agent_name": "Refund Agent", "tool": {"name": "Get Order"}}',
        '{"ip_address": "10.0.0.1 eth0", "email_address": "none given", "status": "Out For Delivery"}',
        '{"customer_name": null, "recipient": "all customers", "owner": "Platform Team", "patient": "yes"}',
    ],
)
def test_text_that_names_nobody_stays(text):
    assert masked(text) == text


def test_a_field_gives_the_name_away_and_the_reply_repeats_it():
    out = masked(
        {
            "tool.result": json.dumps(
                {
                    "customer": {
                        "name": "Ayşe Yılmaz",
                        "address": {"line1": "Gül Sokak 5/3", "city": "İzmir"},
                    },
                    "product": {"name": "Blue Jacket"},
                }
            ),  # as json.dumps writes it, Ay\u015fe
            "reply": "Ayşe, Blue Jacket is on its way to gül sokak 5/3 in İzmir.",
        }
    )
    assert out["reply"] == f"{N}, Blue Jacket is on its way to {A} in İzmir."
    assert json.loads(out["tool.result"]) == {
        "customer": {"name": N, "address": {"line1": A, "city": "İzmir"}},
        "product": {"name": "Blue Jacket"},
    }


@pytest.mark.parametrize(
    "record",
    [
        {"customerName": "Ayşe Yılmaz"},
        {"first_name": "Ayşe", "last_name": "Yılmaz"},
        {"ad": "Ayşe", "soyad": "Yılmaz"},
        {"müşteri_adı": "Ayşe Yılmaz"},
        {"name": "Ayşe Yılmaz", "email": "x@example.com"},
        {"passengers": ["Ali Kaya", "Ayşe Yılmaz"]},
        {"patient": "Ayşe Yılmaz"},
        {"customers": [{"name": "Ayşe Yılmaz"}]},
        {"result": json.dumps({"data": json.dumps({"full_name": "Ayşe Yılmaz"})})},  # JSON in JSON
        {"result": str({"customer_name": "Ayşe Yılmaz"})},  # as Python prints it
        {"result": 'Found: {"customer_name": "Ayşe Yılmaz", "orders": [{"id": "ORD'},  # cut short
    ],
)
def test_every_way_a_record_names_a_person(record):
    out = masked({"tool.result": record, "reply": "Merhaba! Siparişiniz hazır Ayşe Yılmaz"})
    assert "Ay" not in str(out) and "lmaz" not in str(out), out


def test_a_surname_that_is_a_word_in_small_letters_stays_a_word():
    out = masked({"customer_name": "Ali Şahin", "note": "logoda bir şahin var, Şahin aradı"})
    assert out["note"] == f"logoda bir şahin var, {N} aradı"


def test_messages_kept_as_json_text():
    """`json.dumps` writes ş as \\u015f and a line end as \\n, which hides both from the patterns."""
    said = [
        {"role": "user", "content": "Adım Ayşe, adresim Gül Sok. No: 5"},
        {"role": "assistant", "content": "Merhaba Şule,\nYolda Ayşe"},
        {"role": "assistant", "content": "Hello Maria\nIt is on its way"},
    ]
    for text in (json.dumps(said), json.dumps(said, ensure_ascii=False)):
        out = json.loads(masked({"gen_ai.output.messages": text})["gen_ai.output.messages"])
        got = " ".join(m["content"] for m in out)
        assert not any(w in got for w in ("Ayşe", "Şule", "Maria", "Gül")), out
        assert "Yolda" in got and "It is on its way" in got


def test_a_name_that_is_also_a_word_is_masked_as_a_value_only():
    out = masked(
        {"first_name": "Can", "note": "Can you wait? The can is full.", "j": '{"first_name": "Can"}'}
    )
    assert out == {"first_name": N, "note": "Can you wait? The can is full.", "j": f'{{"first_name": "{N}"}}'}


def test_a_name_in_one_span_is_masked_in_the_others_of_the_request():
    def span(n, **attributes):
        return {
            "trace_id": "a" * 32,
            "span_id": f"{n:016x}",
            "name": "s",
            "start_time": "2026-12-04T10:00:00Z",
            "attributes": attributes,
        }

    late = span(1, **{"output.message": "İadeniz yapıldı Ayşe"})  # comes before the span that names her
    tool = span(2, **{"tool.result": '{"customer_name": "Ayşe Yılmaz"}'})
    spans, rejected = normalize_spans([late, "not a span", tool], policy=POLICY)
    assert "Ay" not in str(spans) and [r["span"] for r in rejected] == [1]
    assert {m["type"] for s in spans for m in s["attributes"]["agentrel.redactions"]} == {"person_name"}
    assert "Ay" not in str([m for s in spans for m in s["attributes"]["agentrel.redactions"]])
    # over OTLP, where a span is read only when it is its turn
    attrs = [
        [{"key": k, "value": {"stringValue": v}} for k, v in s["attributes"].items()] for s in (late, tool)
    ]
    raw = [
        {"traceId": "a" * 32, "spanId": f"{n:016x}", "name": "s", "startTimeUnixNano": "1", "attributes": a}
        for n, a in enumerate(attrs, 1)
    ]
    spans, _ = from_otlp_json({"resourceSpans": [{"scopeSpans": [{"spans": raw}]}]}, policy=POLICY)
    assert len(spans) == 2 and "Ay" not in str(spans)


def test_a_short_surname_goes_with_the_first_name():
    out = masked({"first_name": "Mei", "last_name": "Li", "text": "You are Mei Li. Li is also a unit."})
    assert out["text"] == f"You are {N}. Li is also a unit."


def test_a_line_end_in_json_text_is_no_part_of_the_name():
    out = masked({"customer_name": "Ayşe Yılmaz", "j": json.dumps({"c": "Yolda\nAyşe"})})
    assert json.loads(out["j"]) == {"c": f"Yolda\n{N}"}


def test_what_is_learned_turn_by_turn_adds_up():
    policy = POLICY.knowing({"customer_name": "Ayşe Yılmaz"}).knowing("Adım Ali Kaya")
    assert mask_pii("Ayşe ve Ali", policy=policy) == f"{N} ve {N}"


def test_what_was_learned_is_not_kept_for_the_next_request():
    assert N in masked({"customer_name": "Ayşe Yılmaz", "x": "Ayşe"})["x"]
    assert POLICY.known is None and masked("siparişi Ayşe verdi") == "siparişi Ayşe verdi"


def test_off_unless_a_workspace_asks():
    record = {"customer_name": "Ayşe Yılmaz", "text": "Adım Ayşe Yılmaz, 12 Baker Street"}
    assert mask_pii(record, policy=DEFAULT_POLICY) == record
    assert DEFAULT_POLICY.knowing(record) is DEFAULT_POLICY
    assert pii.detect(str(record)) == []
    only = compile_policy({"types": ["address"]})
    assert mask_pii(record, policy=only) == record | {"text": f"Adım Ayşe Yılmaz, {A}"}


def test_the_judge_sees_neither():
    task = JudgeTask(
        criterion="polite",
        rubric="is it polite?",
        turns=[{"role": "user", "content": "nerede?"}, {"role": "assistant", "content": "Yolda Ayşe"}],
        tool_calls=[{"tool": "get_order", "result": {"customer_name": "Ayşe Yılmaz"}}],
    )
    out = masked_task(task, POLICY)
    assert "Ay" not in str(out.turns) + str(out.tool_calls)


def test_the_sdk_masks_them_before_they_leave():
    mask = pii_masker(["person_name", "address"])
    span = {"name": "s", "attributes": {"r": '{"customer_name": "Ayşe Yılmaz"}', "o": "Yolda Ayşe"}}
    out = mask_span(span, mask)
    assert "Ay" not in str(out) and len(out["attributes"]["agentrel.redactions"]) == 2
    found = []
    one = mask.knowing({"customer_name": "Ayşe Yılmaz"})
    assert mask_value("Yolda Ayşe", one, "output", found) == f"Yolda {N}"
    assert found == [{"type": "person_name", "preview": N, "path": "output"}]
    assert pii_masker().knowing("Adım Ayşe")("Adım Ayşe")[0] == "Adım Ayşe"


def test_the_otel_exporter_learns_from_the_whole_batch():
    from agentrel_sdk.otel import MaskingSpanExporter
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    out = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(MaskingSpanExporter(out, pii_masker(["person_name"]))))
    tracer = provider.get_tracer("t")
    with tracer.start_as_current_span("reply") as s:
        s.set_attribute("output.message", "Yolda Ayşe")
    with tracer.start_as_current_span("tool") as s:
        s.set_attribute("tool.result", '{"customer_name": "Ayşe Yılmaz"}')
    provider.shutdown()
    seen = [dict(s.attributes) for s in out.get_finished_spans()]
    assert len(seen) == 2 and "Ay" not in str(seen)


@pytest.mark.parametrize(
    "piece",
    [
        "Ayşe ",
        "1 ",
        "A1. ",
        "Mah. ",
        "1 Aa Aa Aa Aa ",
        '"name": "',
        "Adım ",
        "1 Aa ",
        "'",
        '["',
        "a Mah. No 1, ",
    ]
    + ["Dear ", " ", "Aa'Aa", '{"customer_name":"Ali Kaya"},', "Customer Ali "],
)
def test_no_text_makes_it_slow(piece):
    """The time grows with the text and not faster: 8 times the text in well under 30 times the time."""

    def took(size):
        text = piece * (size // len(piece))
        best = 9.0
        for _ in range(3):
            began = time.perf_counter()
            pii.mask(text, people.PEOPLE_TYPES)
            best = min(best, time.perf_counter() - began)
        return best

    assert took(80_000) < max(30 * took(10_000), 0.05)


def test_thousands_of_people_at_once():
    customers = [
        {"customer_name": f"Ali Kaya{chr(97 + i % 26)}{chr(97 + i // 26 % 26)}{chr(97 + i // 676)}"}
        for i in range(5_000)
    ]
    began = time.perf_counter()
    out = masked({"customers": customers, "text": "Ali " * 20_000})
    assert "Ali" not in str(out) and time.perf_counter() - began < 5
