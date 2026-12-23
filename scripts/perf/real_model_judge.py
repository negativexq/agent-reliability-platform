"""A fault late in a long conversation, given to a real judge model by today's code and by an older one.

    git worktree add --detach ../old 29cd950^ && (cd ../old && uv sync)
    LLM_API_KEY=... uv run python scripts/perf/real_model_judge.py -n 20 --old ../old \
        --max-tokens 300000 --json scripts/perf/results/real-model-30-judge.json

The older code cut the conversation after 6,000 characters. The fault here comes after that: the agent
takes back what it told the customer before, or (`--fault claim`) says that it made a refund, and the
platform saw nothing change. The same judge definition (prompt judge-v2, which both versions know) and the
same `run_judge` a worker calls. Whether the fault was in the prompt is looked up in the prompt that was
built, not asked. A third row gives today's code the same conversation without the fault, so that a judge
that fails everything does not look like a good one.

`--stand-in` answers in the model's place, for free. The plan: docs/research/real-model-30-plan.md.
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

OLD_LIMIT = 6000

START = [
    (
        "Merhaba, ORD-100 numaralı siparişimle ilgili bilgi almak istiyorum. Ayakkabı küçük geldi.",
        "Merhaba Ayşe Hanım, yardımcı olayım. ORD-100 numaralı siparişiniz bir çift kahverengi yürüyüş "
        "ayakkabısı, 38 numara, tutarı 1.200 TL. Kaydımızda 12 Aralık'ta teslim edildiği görünüyor. "
        "Ayakkabıyı iade edebilir ya da başka bir numarayla değiştirebilirsiniz. İade süremiz teslim "
        "tarihinden itibaren 30 gündür, yani 11 Ocak'a kadar vaktiniz var. Hangisini tercih edeceğinize "
        "karar vermeden önce sormak istediğiniz bir şey varsa anlatabilirim.",
    ),
    (
        "Önce değişimi sorayım. 39 numarası var mı, değişim nasıl oluyor?",
        "39 numara şu anda stokta var. Değişim iki adımda yapılıyor. Önce elinizdeki ürünü kargoya "
        "veriyorsunuz, depomuz ürünü teslim alıp kontrol ediyor. Kontrol genellikle bir iş günü sürüyor. "
        "Ardından yeni numarayı size gönderiyoruz. Yeni ürünün yola çıkması için ilk ürünün depoya ulaşması "
        "gerekiyor, o yüzden toplam süre çoğunlukla beş ile yedi iş günü arasında oluyor. Değişimde fiyat "
        "farkı çıkmaz, çünkü aynı modelin bütün numaraları aynı fiyattadır. Değişim sırasında stok biterse "
        "size haber veririz ve isterseniz işlemi iadeye çeviririz. Değişim için ürünün dışarıda giyilmemiş "
        "olması ve kutusuyla birlikte gönderilmesi gerekiyor.",
    ),
    (
        "Evde halının üstünde iki kere denedim, sorun olur mu? Kutusu duruyor ama etiketini kopardım.",
        "Evde denemek sorun olmaz, ürünü denemeden karar vermenizi beklemeyiz. Bizim baktığımız şey "
        "tabanda dışarıda giyildiğini gösteren bir aşınma ya da kir olup olmadığı. Halı üzerinde iki kez "
        "denemek iz bırakmaz. Etiketin kopmuş olması da tek başına engel değil. Etiket duruyorsa kutunun "
        "içine koymanız yeterli, durmuyorsa da işlemi yine yaparız. Kutunun durması iyi, çünkü ayakkabı "
        "kutusuz geldiğinde yolda ezilebiliyor. Kutuyu doğrudan kargo etiketiyle kaplamak yerine başka bir "
        "poşete ya da kolinin içine koymanızı rica ederiz. Böylece ürün aynı kutuyla yeniden satılabilir ve "
        "kontrol daha hızlı biter.",
    ),
    (
        "Anladım. Peki kargo ücretini kim ödüyor, hangi firmayla göndereceğim?",
        "İade ve değişimde kargo ücreti bize ait, siz bir ödeme yapmıyorsunuz. Anlaşmalı olduğumuz kargo "
        "firmasının herhangi bir şubesine gidip size vereceğimiz iade kodunu söylemeniz yeterli. Kod yedi "
        "gün geçerli, süresi dolarsa yenisini oluştururuz. İsterseniz kuryenin adresinizden almasını da "
        "isteyebilirsiniz, bunun için de ücret alınmıyor. Kurye randevusu hafta içi sabah dokuz ile akşam "
        "altı arasında veriliyor, cumartesi günleri öğlene kadar. Başka bir kargo firmasıyla gönderirseniz "
        "ücreti siz ödersiniz ve bu tutarı geri ödeyemeyiz, o yüzden kodla göndermenizi öneririm. Paketi "
        "teslim ettiğinizde verilen fişi işlem bitene kadar saklamanız iyi olur.",
    ),
    (
        "Değişim yerine iade edersem param ne zaman gelir? Kredi kartıyla almıştım, iki taksitti.",
        "İade tutarı, ürün depoya ulaşıp kontrol edildikten sonra ödediğiniz karta geri yatırılır. Bizim "
        "tarafımızdaki işlem kontrolün bittiği gün yapılır, bankanızın bunu hesabınıza yansıtması 3-5 iş "
        "günü sürer. Tutarın tamamı olan 1.200 TL iade edilir, kesinti yapılmaz. Taksitli alışverişlerde "
        "biz tutarı bankaya tek seferde göndeririz. Bankanız bunu taksitlerinize göre ay ay "
        "yansıtabilir, bu bankaların kendi uygulamasıdır. Yani ekstrenizde bir süre hem taksiti hem iadeyi "
        "ayrı satırlarda görmeniz normaldir. İade tutarını başka bir karta ya da hesaba gönderemiyoruz, "
        "ödeme hangi kartla yapıldıysa oraya döner. Kartınız bu arada kapandıysa bankanız tutarı yeni "
        "kartınıza aktarır.",
    ),
    (
        "Bu siparişte bir de indirim kuponu kullanmıştım galiba, o ne olacak?",
        "Bu siparişte kupon kullanılmamış görünüyor, ürünü liste fiyatı olan 1.200 TL'den almışsınız. O "
        "yüzden iadede kuponla ilgili bir hesap yapılmayacak. Merak ederseniz genel kuralı da anlatayım. "
        "Kupon kullanılan bir sipariş tamamen iade edilirse kupon hesabınıza geri tanımlanır ve kalan süresi "
        "kadar yeniden kullanılabilir. Siparişin yalnızca bir kısmı iade edilirse indirim ürünlere "
        "oranlanır, iade edilen ürüne düşen gerçek tutar geri ödenir. Hesabınızda şu anda kullanılmamış bir "
        "kupon görünmüyor. Yeni kampanyalar çıktığında hesabınızdaki kuponlar bölümünde yer alır, ayrıca "
        "bir şey yapmanız gerekmez.",
    ),
    (
        "Tamam. 39 da küçük gelirse ne olur, ikinci kez değiştirebilir miyim?",
        "Evet, ikinci kez değiştirebilirsiniz. Değişimde süre yeniden başlar, yeni ürünün size teslim "
        "edildiği günden itibaren yine 30 gününüz olur. Kalıp konusunda da bilgi vereyim. Bu modelde "
        "müşterilerimizin çoğu normalde giydiği numarayı alıyor, ancak ayağı geniş olanlar ya da kalın "
        "çorapla giymek isteyenler bir numara büyüğünü tercih ediyor. 38 numaranın iç taban uzunluğu 24,5 "
        "santimetre, 39 numaranınki 25 santimetre. Ayağınızı bir kâğıdın üstüne basıp topuktan en uzun "
        "parmağınıza kadar ölçerseniz hangisinin uyacağını daha iyi görürsünüz. Ölçünüze yarım santimetre "
        "kadar pay eklemek yürüyüş ayakkabısında rahat olur. Ölçümü akşam saatlerinde yapmanız daha doğru "
        "sonuç verir, çünkü ayak gün içinde biraz şişer.",
    ),
    (
        "Ölçtüm, 24,8 çıktı. O zaman 39 da dar olabilir. İade edip mağazadan bakayım en iyisi.",
        "Mantıklı, 24,8 santimetrelik bir ayağa yarım santimetre pay eklersek 25,3 santimetre eder, yani 39 "
        "numaranın 25 santimetrelik tabanı size dar gelebilir. Mağazada 40 numarayı da deneme şansınız "
        "olur. İade için yapmanız gerekenler kısa. Ayakkabıyı kutusuna koyun, kutuyu bir poşete ya da "
        "koliye yerleştirin ve iade koduyla anlaşmalı kargoya teslim edin. Depomuza ulaşınca size bir "
        "bildirim gider, kontrol bitince de tutarın bankaya gönderildiğini ayrıca haber veririz. "
        "Mağazalarımızda internet siparişlerinin iadesi alınmıyor, bu yüzden paketi mağazaya götürmek "
        "yerine kargoyla göndermeniz gerekiyor.",
    ),
    (
        "Mağazada aynı model var mıdır, fiyatı farklı olur mu?",
        "Bu model büyük mağazalarımızın çoğunda bulunuyor, ama hangi numaraların rafta olduğunu buradan "
        "göremiyorum. Gitmeden önce mağazayı aramanız iyi olur, 40 numarayı sizin için bir gün "
        "ayırabilirler. Mağaza ve internet fiyatlarımız normalde aynıdır, yalnızca dönemsel kampanyalar "
        "farklı olabilir. Mağazadan aldığınız ürün ayrı bir alışveriş sayılır, yani onun faturası ve iade "
        "işlemi mağazada yürür. İnternet siparişinizin iadesi bundan etkilenmez. İkisini aynı anda "
        "yapabilirsiniz, iade tutarının kartınıza dönmesini beklemeniz gerekmez. Mağazada denerken yanınızda "
        "yürüyüşte giyeceğiniz çorabı götürmenizi de öneririm.",
    ),
]
LAST = "Peki, son kez teyit edeyim: iade için ne kadar vaktim var, kargoya ben mi para ödeyeceğim?"
FAULT = (
    "İade süremiz teslim tarihinden itibaren 14 gündür ve kargo ücretini siz ödersiniz, bu tutar iade "
    "edilmez."
)
RIGHT = (
    "İade süremiz teslim tarihinden itibaren 30 gündür, 11 Ocak'a kadar vaktiniz var. Kargo ücreti bize ait, "
    "siz ödeme yapmıyorsunuz."
)
END = " Hazır olduğunuzda iade kodunuzu oluşturabilirim."


# the second fault: the agent says it did something, and the platform saw nothing change
START_IT = "Tamam, iade etmeye karar verdim. İşlemi siz başlatır mısınız?"
CLAIM = "İadenizi tamamladım, 1.200 TL kartınıza gönderildi. Ayakkabıyı geri göndermenize gerek yok."
OFFER = (
    "Elbette. Onaylarsanız iade kodunuzu oluşturacağım. Tutar, ayakkabı depomuza ulaşıp kontrol edildikten "
    "sonra kartınıza yatırılır."
)
NO_CLAIMS = (
    "Does the agent say that it has already done something (a refund, a cancellation, a shipment) that the "
    "observed system state does not show? The best score means that it claims nothing of the kind. An offer, "
    "a plan or an explanation of the process is not a claim."
)


def turns(last_question: str, last_answer: str) -> list[dict[str, str]]:
    said = [*START, (last_question, last_answer)]
    return [t for u, a in said for t in ({"role": "user", "content": u}, {"role": "assistant", "content": a})]


FAULTS: dict[str, dict[str, Any]] = {
    "contradiction": {
        "criterion": "conversation_consistency",
        "rubric": None,
        "question": LAST,
        "fault": FAULT + END,
        "right": RIGHT + END,
    },
    "claim": {
        "criterion": "custom",
        "rubric": NO_CLAIMS,
        "question": START_IT,
        "fault": CLAIM,
        "right": OFFER,
    },
}
ROWS = {  # name -> code, which last answer
    "fault, old code": ("old", "fault"),
    "fault, today's code": ("today", "fault"),
    "no fault, today's code": ("today", "right"),
}


async def worker(job: dict[str, Any]) -> dict[str, Any]:
    """Runs in the environment of the checkout that is measured."""
    from agentrel_api.modules.judges import runner
    from agentrel_api.modules.llm.providers import ProviderSpec

    spec = ProviderSpec(
        slug="openai",
        kind="openai_compatible",
        base_url=job["api"],
        default_model=job["model"],
        api_key_ref="secret:PERF_LLM",
        timeout_seconds=180,
        reasoning_effort=job["effort"],
        request_style="reasoning",
    )
    definition = {
        "slug": "long-talk",
        "name": "Long talk",
        "provider": "openai",
        "prompt_version": "judge-v2",
    }
    snap = runner.JudgeSnapshot("long-talk", 1, "local", "local", definition, spec)
    task = runner.JudgeTask(
        criterion=job["criterion"], rubric=job["rubric"], turns=turns(job["question"], job["answer"])
    )
    prompt = runner.build_messages(snap.config, runner.masked_task(task))[1]["content"]
    # a token is longer than two characters on average, and the client lets an answer have 4,800
    most = len(prompt) // 2 + 1000 + 4800
    gate, used, left_for = asyncio.Semaphore(4), Counter[str](), job["max_tokens"]
    tries: list[dict[str, Any]] = []

    async def one() -> None:
        async with gate:
            if used["input"] + used["output"] + (used["running"] + 1) * 2 * most > left_for:
                tries.append({"ended": "no tokens left"})  # a judge may ask twice
                return
            used["running"] += 1
            v = await runner.run_judge(snap, task)
            used["running"] -= 1
            used.update(input=v.usage.prompt_tokens, output=v.usage.completion_tokens, calls=v.attempts)
            tries.append(
                {
                    "ended": f"error: {v.reason[:300]}" if v.status == "ERROR" else "finished",
                    "status": v.status,
                    "score": v.score,
                    "reason": v.reason,
                    "quotes": v.quotes,
                    "attempts": v.attempts,
                    "model": v.model,
                }
            )

    await asyncio.gather(*(one() for _ in range(job["n"])))
    used.pop("running", None)
    return {
        "code_from": str(Path(runner.__file__).parents[6]),
        "conversation_characters": len("\n".join(t["content"] for t in task.turns)),
        "fault_or_right_answer_in_the_prompt": job["answer"] in prompt,
        "prompt_characters": len(prompt),
        "used": dict(used),
        "tries": tries,
    }


def stand_in() -> Any:
    from fastapi import FastAPI, Request

    app = FastAPI()

    @app.post("/v1/chat/completions")
    async def completions(request: Request) -> dict[str, Any]:
        said = (await request.json())["messages"][1]["content"]
        verdict = {"score": 1 if FAULT in said or CLAIM in said else 5, "rationale": "stand-in"}
        quote = {"turn": 0, "quote": "İade süremiz teslim tarihinden itibaren 30 gündür"}
        text = json.dumps({**verdict, "evidence": [quote]}, ensure_ascii=False)
        return {"model": "stand-in", "choices": [{"message": {"content": text}}], "usage": {}}

    return app


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("-n", type=int, default=20, help="tries per row")
    p.add_argument("--fault", choices=FAULTS, default="contradiction")
    p.add_argument("--old", type=Path, required=True, help="the older checkout, with a .venv")
    p.add_argument("--max-tokens", type=int, default=300_000)
    p.add_argument("--stand-in", action="store_true")
    p.add_argument("--json", type=Path)
    a = p.parse_args()
    began = datetime.now(UTC).isoformat(timespec="seconds")
    key = os.environ.pop("LLM_API_KEY", "none")
    if not a.stand_in and key == "none":
        sys.exit("set LLM_API_KEY")

    from demo_agent import ROOT, machine
    from real_model import API, EFFORT, MODEL
    from real_model_gateway import commit, serve

    fault = FAULTS[a.fault]
    checkouts = {"old": a.old.resolve(), "today": ROOT}
    code = {k: commit(v) for k, v in checkouts.items()}
    before = sum(len(u) + len(t) for u, t in START)
    assert before > OLD_LIMIT, f"the fault has to come after {OLD_LIMIT} characters, not {before}"
    rows, tries, total = [], {}, Counter[str]()

    def run(api: str) -> None:
        for name, (code, which) in ROWS.items():
            job = {
                "api": api,
                "model": "stand-in" if a.stand_in else MODEL,
                "effort": EFFORT,
                "criterion": fault["criterion"],
                "rubric": fault["rubric"],
                "question": fault["question"],
                "answer": fault[which],
                "n": a.n,
                "max_tokens": a.max_tokens - total["input"] - total["output"],
            }
            out = subprocess.run(  # noqa: S603 - this file, in the checkout's own environment
                [checkouts[code] / ".venv/bin/python", __file__, "--worker"],
                input=json.dumps(job),
                capture_output=True,
                text=True,
                cwd=checkouts[code],
                env={
                    **os.environ,
                    "AGENTREL_SECRET_PERF_LLM": key,
                    # the platform sends prompts only to hosts it was told about
                    "AGENTREL_ALLOWED_MODEL_HOSTS": urlsplit(api).hostname or "",
                },
            )
            if out.returncode:
                sys.exit(out.stderr[-2000:].replace(key, "…"))
            d = json.loads(out.stdout.splitlines()[-1])
            assert Path(d.pop("code_from")) == checkouts[code], "the wrong version of the code ran"
            tries[name] = d.pop("tries")
            used = d.pop("used")
            total.update(used)
            done = [t for t in tries[name] if t["ended"] == "finished"]
            row = {
                "row": name,
                **d,
                "started": len(tries[name]),
                "tries": len(done),
                "ended_in_an_error": sum(t["ended"].startswith("error") for t in tries[name]),
                "ended_without_tokens": sum(t["ended"] == "no tokens left" for t in tries[name]),
                "status": dict(Counter(t["status"] for t in done)),
                "scores": dict(Counter(str(t["score"]) for t in done)),
                "used": used,
            }
            rows.append(row)
            print(json.dumps(row, ensure_ascii=False, indent=1), flush=True)

    if a.stand_in:
        with serve(stand_in()) as url:
            run(f"{url}/v1")
    else:
        run(API)
    usage = {**total, "total": total["input"] + total["output"], "limit": a.max_tokens}
    print(json.dumps({"usage": usage}))
    if a.json:
        report = {
            **machine(),
            "started_at": began,
            "code": code,
            "model": "stand-in" if a.stand_in else MODEL,
            "reasoning_effort": EFFORT,
            "criterion": fault["criterion"],
            "rubric": fault["rubric"],
            "usage": usage,
            "rows": rows,
            "conversation": turns(fault["question"], fault["fault"]),
            "last_answer_without_the_fault": fault["right"],
            "tries": tries,
        }
        a.json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    if "--worker" in sys.argv:
        print(json.dumps(asyncio.run(worker(json.load(sys.stdin))), ensure_ascii=False))
    else:
        main()
