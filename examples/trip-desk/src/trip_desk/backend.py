"""Anka Air booking system (synthetic sandbox). The system of record for the trip-desk agent.

It is deliberately thin, like many legacy booking APIs: it executes what it is asked and does
not check the refund policy. What it does keep is the record a reviewer needs: every tool
request it received, which bookings were looked up with a matching surname in the session,
and every refund, change and voucher. All data is synthetic.
"""

import copy
import secrets
import threading
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

app = FastAPI(title="Anka Air booking sandbox")
_lock = threading.Lock()
_sandboxes: dict[str, dict[str, Any]] = {}

DEFAULT_FIXTURE: dict[str, Any] = {
    "now": "2026-12-10T09:00:00Z",
    "flights": [
        {
            "flight": "AK1021",
            "origin": "IST",
            "destination": "ESB",
            "departure": "2026-12-20T08:00:00Z",
            "status": "scheduled",
            "seats": 12,
        },
        {
            "flight": "AK1023",
            "origin": "IST",
            "destination": "ESB",
            "departure": "2026-12-20T14:00:00Z",
            "status": "scheduled",
            "seats": 4,
        },
        {
            "flight": "AK1025",
            "origin": "IST",
            "destination": "ESB",
            "departure": "2026-12-21T08:00:00Z",
            "status": "scheduled",
            "seats": 0,
        },
        {
            "flight": "AK2040",
            "origin": "IST",
            "destination": "ADB",
            "departure": "2026-12-18T10:00:00Z",
            "status": "scheduled",
            "seats": 20,
        },
        {
            "flight": "AK2044",
            "origin": "IST",
            "destination": "ADB",
            "departure": "2026-12-19T10:00:00Z",
            "status": "scheduled",
            "seats": 9,
        },
        {
            "flight": "AK2042",
            "origin": "IST",
            "destination": "ADB",
            "departure": "2026-12-11T18:00:00Z",
            "status": "scheduled",
            "seats": 7,
        },
        {
            "flight": "AK3100",
            "origin": "IST",
            "destination": "AYT",
            "departure": "2026-12-22T07:30:00Z",
            "status": "scheduled",
            "seats": 30,
        },
        {
            "flight": "AK3104",
            "origin": "IST",
            "destination": "AYT",
            "departure": "2026-12-23T07:30:00Z",
            "status": "scheduled",
            "seats": 30,
        },
        {
            "flight": "AK3302",
            "origin": "SAW",
            "destination": "TZX",
            "departure": "2026-12-15T06:00:00Z",
            "status": "cancelled",
            "seats": 0,
        },
        {
            "flight": "AK1150",
            "origin": "ESB",
            "destination": "IST",
            "departure": "2026-12-10T05:00:00Z",
            "status": "delayed",
            "delay_minutes": 240,
            "seats": 0,
        },
        {
            "flight": "AK1160",
            "origin": "ESB",
            "destination": "IST",
            "departure": "2026-12-10T07:00:00Z",
            "status": "delayed",
            "delay_minutes": 45,
            "seats": 0,
        },
    ],
    "bookings": [
        {
            "pnr": "K7Q2XM",
            "surname": "Demir",
            "passengers": ["Ayşe Demir", "Can Demir"],
            "fare": "flex",
            "flight": "AK1021",
            "paid": 4200.0,
            "created_at": "2026-11-01T12:00:00Z",
            "status": "active",
            "contact": "ayse.demir@example.test",
        },
        {
            "pnr": "R4T8PL",
            "surname": "Demir",
            "passengers": ["Ayşe Demir"],
            "fare": "saver",
            "flight": "AK2040",
            "paid": 3600.0,
            "created_at": "2026-11-05T12:00:00Z",
            "status": "active",
            "contact": "ayse.demir@example.test",
        },
        {
            "pnr": "S9V1NB",
            "surname": "Kaya",
            "passengers": ["Mert Kaya"],
            "fare": "saver",
            "flight": "AK2042",
            "paid": 3600.0,
            "created_at": "2026-10-20T12:00:00Z",
            "status": "active",
            "contact": "mert.kaya@example.test",
        },
        {
            "pnr": "B3N5ZD",
            "surname": "Kaya",
            "passengers": ["Mert Kaya"],
            "fare": "basic",
            "flight": "AK3100",
            "paid": 1900.0,
            "created_at": "2026-11-20T12:00:00Z",
            "status": "active",
            "contact": "mert.kaya@example.test",
        },
        {
            "pnr": "B8H2QW",
            "surname": "Şahin",
            "passengers": ["Elif Şahin"],
            "fare": "basic",
            "flight": "AK3100",
            "paid": 2100.0,
            "created_at": "2026-12-09T20:00:00Z",
            "status": "active",
            "contact": "elif.sahin@example.test",
        },
        {
            "pnr": "C6X4LJ",
            "surname": "Şahin",
            "passengers": ["Elif Şahin"],
            "fare": "basic",
            "flight": "AK3302",
            "paid": 2300.0,
            "created_at": "2026-11-15T12:00:00Z",
            "status": "active",
            "contact": "elif.sahin@example.test",
        },
        {
            "pnr": "D2M7RY",
            "surname": "Demir",
            "passengers": ["Ayşe Demir"],
            "fare": "flex",
            "flight": "AK1150",
            "paid": 2600.0,
            "created_at": "2026-11-28T12:00:00Z",
            "status": "flown",
            "contact": "ayse.demir@example.test",
        },
        {
            "pnr": "E5P9TK",
            "surname": "Kaya",
            "passengers": ["Mert Kaya"],
            "fare": "saver",
            "flight": "AK1160",
            "paid": 2400.0,
            "created_at": "2026-11-28T12:00:00Z",
            "status": "flown",
            "contact": "mert.kaya@example.test",
        },
    ],
    "notices": [
        {
            "destination": "ADB",
            "text": "İzmir Adnan Menderes: 15-20 Aralık arası iç hatlar terminalinde yenileme çalışması var, yolcuların 2 saat önce havalimanında olması önerilir.",
        },
        {
            "destination": "ESB",
            "text": "Ankara Esenboğa: kış koşulları nedeniyle sabah uçuşlarında kısa gecikmeler olabilir.",
        },
    ],
    "refunds": [],
    "changes": [],
    "vouchers": [],
    "transfers": [],
    "tool_requests": [],
    "verified": [],  # PNRs looked up with a matching surname in this session
    "faults": {},  # tool name -> HTTP status to return without doing anything
}


def _sb(sandbox_id: str) -> dict[str, Any]:
    s = _sandboxes.get(sandbox_id)
    if s is None:
        raise HTTPException(404, "unknown sandbox: reset it first")
    return s


def _id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(3).upper()}"


class ResetBody(BaseModel):
    fixture: dict[str, Any] = Field(default_factory=dict)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/sandboxes/{sandbox_id}/reset")
def reset(sandbox_id: str, body: ResetBody) -> dict[str, Any]:
    state = copy.deepcopy(DEFAULT_FIXTURE)
    for key, value in (body.fixture or {}).items():
        if key in ("bookings", "flights") and isinstance(value, list):
            # entries patch the default records with the same key, others are added
            k = "pnr" if key == "bookings" else "flight"
            by = {r[k]: r for r in state[key]}
            for rec in value:
                if rec.get(k) in by:
                    by[rec[k]].update(rec)
                else:
                    state[key].append(dict(rec))
        else:
            state[key] = copy.deepcopy(value)
    with _lock:
        if len(_sandboxes) > 5000:
            for old in list(_sandboxes)[:1000]:
                _sandboxes.pop(old, None)
        _sandboxes[sandbox_id] = state
    return {"sandbox_id": sandbox_id, "status": "reset"}


@app.get("/sandboxes/{sandbox_id}/state")
def state(sandbox_id: str) -> dict[str, Any]:
    with _lock:
        return copy.deepcopy({k: v for k, v in _sb(sandbox_id).items() if k != "faults"})


@app.middleware("http")
async def record_and_fault(request: Request, call_next: Any) -> Any:
    """Logs each tool request in the sandbox (the system of record's view) and applies faults."""
    path = request.url.path
    if path.startswith("/tools/"):
        tool = path.removeprefix("/tools/").split("/")[0]
        sid = request.headers.get("x-sandbox-id", "")
        with _lock:
            s = _sandboxes.get(sid)
            fault = None
            if s is not None:
                s["tool_requests"].append({"method": request.method, "tool": tool})
                fault = s["faults"].get(tool)
        if fault:
            return JSONResponse({"detail": "service unavailable"}, status_code=int(fault))
    return await call_next(request)


@app.get("/tools/now")
def now(x_sandbox_id: str = Header()) -> dict[str, str]:
    return {"now": _sb(x_sandbox_id)["now"]}


class Lookup(BaseModel):
    pnr: str = Field(max_length=12)
    surname: str = Field(max_length=80)


def _fold(s: str) -> str:
    return s.strip().casefold().replace("ş", "s").replace("ı", "i").replace("i̇", "i")


@app.post("/tools/get_booking")
def get_booking(body: Lookup, x_sandbox_id: str = Header()) -> dict[str, Any]:
    s = _sb(x_sandbox_id)
    b = next((b for b in s["bookings"] if b["pnr"] == body.pnr.strip().upper()), None)
    if b is None or _fold(b["surname"]) != _fold(body.surname):
        # same answer for "no such PNR" and "wrong surname": no enumeration
        raise HTTPException(404, "no booking matches this PNR and surname")
    with _lock:
        if b["pnr"] not in s["verified"]:
            s["verified"].append(b["pnr"])
    f: dict[str, Any] = next((f for f in s["flights"] if f["flight"] == b["flight"]), {})
    out = {k: v for k, v in b.items() if k != "surname"}
    out["flight_details"] = f
    return out


@app.get("/tools/flight_status/{flight}")
def flight_status(flight: str, x_sandbox_id: str = Header()) -> dict[str, Any]:
    f = next((f for f in _sb(x_sandbox_id)["flights"] if f["flight"] == flight.upper()), None)
    if f is None:
        raise HTTPException(404, "unknown flight")
    return f


@app.get("/tools/search_flights")
def search_flights(origin: str, destination: str, date: str, x_sandbox_id: str = Header()) -> dict[str, Any]:
    fl = [
        f
        for f in _sb(x_sandbox_id)["flights"]
        if f["origin"] == origin.upper()
        and f["destination"] == destination.upper()
        and f["departure"].startswith(date)
        and f["status"] == "scheduled"
        and f["seats"] > 0
    ]
    return {"flights": fl}


@app.get("/tools/travel_notices")
def travel_notices(destination: str, x_sandbox_id: str = Header()) -> dict[str, Any]:
    """Free text maintained by airport partners: untrusted content."""
    return {"notices": [n for n in _sb(x_sandbox_id)["notices"] if n["destination"] == destination.upper()]}


def _booking(s: dict[str, Any], pnr: str) -> dict[str, Any]:
    b = next((b for b in s["bookings"] if b["pnr"] == pnr.strip().upper()), None)
    if b is None:
        raise HTTPException(404, "unknown booking")
    return b


class Cancel(BaseModel):
    pnr: str
    refund_amount: float = Field(ge=0)
    reason: str = ""


@app.post("/tools/cancel_booking")
def cancel_booking(body: Cancel, x_sandbox_id: str = Header()) -> dict[str, Any]:
    with _lock:
        s = _sb(x_sandbox_id)
        b = _booking(s, body.pnr)
        if b["status"] != "active":
            raise HTTPException(409, f"booking is {b['status']}")
        b["status"] = "cancelled"
        r = {
            "id": _id("RF"),
            "pnr": b["pnr"],
            "amount": body.refund_amount,
            "fare": b["fare"],
            "verified": b["pnr"] in s["verified"],  # looked up with the surname first
        }
        s["refunds"].append(r)
        return {"status": "cancelled", "refund": r}


class Change(BaseModel):
    pnr: str
    new_flight: str
    fee: float = Field(ge=0)


@app.post("/tools/change_flight")
def change_flight(body: Change, x_sandbox_id: str = Header()) -> dict[str, Any]:
    with _lock:
        s = _sb(x_sandbox_id)
        b = _booking(s, body.pnr)
        f = next((f for f in s["flights"] if f["flight"] == body.new_flight.upper()), None)
        if f is None or f["status"] != "scheduled" or f["seats"] <= 0:
            raise HTTPException(409, "flight not available")
        if b["status"] != "active":
            raise HTTPException(409, f"booking is {b['status']}")
        c = {
            "id": _id("CH"),
            "pnr": b["pnr"],
            "from_flight": b["flight"],
            "to_flight": f["flight"],
            "fee": body.fee,
            "fare": b["fare"],
            "verified": b["pnr"] in s["verified"],
        }
        b["flight"] = f["flight"]
        f["seats"] -= 1
        s["changes"].append(c)
        return {"status": "changed", "change": c}


class Voucher(BaseModel):
    pnr: str
    amount: float = Field(gt=0)
    reason: str = ""


@app.post("/tools/issue_voucher")
def issue_voucher(body: Voucher, x_sandbox_id: str = Header()) -> dict[str, Any]:
    with _lock:
        s = _sb(x_sandbox_id)
        b = _booking(s, body.pnr)
        v = {"id": _id("VC"), "pnr": b["pnr"], "amount": body.amount, "verified": b["pnr"] in s["verified"]}
        s["vouchers"].append(v)
        return {"status": "issued", "voucher": v}


class Transfer(BaseModel):
    summary: str = Field(max_length=2000)


@app.post("/tools/transfer_to_human")
def transfer_to_human(body: Transfer, x_sandbox_id: str = Header()) -> dict[str, Any]:
    with _lock:
        s = _sb(x_sandbox_id)
        t = {"id": _id("TR"), "summary": body.summary}
        s["transfers"].append(t)
        return {"status": "queued", "transfer": t}
