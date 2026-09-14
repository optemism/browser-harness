"""Venmo web Pay/Request flow — drive in ONE browser-harness session.

Usage (inside a browser-harness `-c` invocation, helpers are globals):

    exec(open(".../domain-skills/venmo/flow.py").read())
    send_batch([
        {"label": "andy", "handle": "notandycai", "amount": 300, "note": "TechSaaS/gst-..."},
        ...
    ])

Safety gates (a request is submitted ONLY if ALL hold):
  1. The recipient dropdown has a row whose text contains "@<handle>" exactly.
  2. After fill, the Amount field reads back == requested amount.
  3. After fill, the note textarea reads back == requested note (exact).
On any mismatch the item is ABORTED before submit (no money requested) and a
screenshot is saved. Clicks "Request" then "Confirm" — never "Pay".

Gotchas learned:
  - DPR can be 2.5; screenshots are device px, click_at_xy is CSS px → always
    drive off getBoundingClientRect (CSS px), never image pixels.
  - Amount input: aria-label="Amount". To field placeholder
    "Business, name or @username". Note textarea placeholder "What's this for?".
  - Two submit buttons on compose: "Pay" (left) and "Request" (right). Then a
    confirm modal exposes "Confirm" / "Pay without confirming" / "Cancel
    transaction" — click ONLY "Confirm".
  - Reset between items with goto_url(PAY_URL).
"""
import json, re

PAY_URL = "https://account.venmo.com/pay"


def _loc(kind, match):
    """Center (CSS px) of the first input/textarea whose aria-label (kind='aria')
    or placeholder (kind='ph') equals `match`."""
    return js(f"""
    const kind={json.dumps(kind)}, m={json.dumps(match)};
    const el=[...document.querySelectorAll('input,textarea')].find(e=>{{
      const v = kind==='aria' ? (e.getAttribute('aria-label')||'') : (e.placeholder||'');
      return v===m;
    }});
    if(!el) return null;
    const r=el.getBoundingClientRect();
    return {{cx:Math.round(r.x+r.width/2), cy:Math.round(r.y+r.height/2)}};
    """)


def _focus_type(loc, text):
    click_at_xy(loc["cx"], loc["cy"]); wait(0.4)
    press_key("a", modifiers=4)  # Cmd+A select-all (clear)
    wait(0.15)
    type_text(text); wait(0.4)


def _btn(label):
    """Center of a visible button whose trimmed text == label."""
    return js(f"""
    const want={json.dumps(label)};
    for(const e of document.querySelectorAll('button,[role=button]')){{
      if((e.textContent||'').trim()===want){{
        const r=e.getBoundingClientRect();
        if(r.width>0&&r.height>0&&r.x>0&&r.y>0) return {{cx:Math.round(r.x+r.width/2),cy:Math.round(r.y+r.height/2)}};
      }}
    }}
    return null;
    """)


def send_one(item, do_confirm=True):
    handle = item["handle"].lstrip("@")
    amount = str(item["amount"])
    note = item["note"]
    label = item.get("label", handle)
    out = {"label": label, "handle": handle, "amount": amount}

    goto_url(PAY_URL); wait_for_load(); wait(2.0)

    to = _loc("ph", "Business, name or @username")
    if not to:
        out["error"] = "no To field"; return out
    _focus_type(to, handle); wait(2.5)

    # Pick the WIDEST qualifying row (the full clickable result), excluding the
    # results container which carries the "People/Business/Charities" tab text
    # (>45 chars) and is NOT the clickable row.
    row = js(f"""
      const want=('@'+{json.dumps(handle)}).toLowerCase();
      let best=null;
      for(const e of document.querySelectorAll('li,[role=option],div,button,a')){{
        const t=(e.textContent||'').trim(); const r=e.getBoundingClientRect();
        if(t.toLowerCase().includes(want)&&t.length<45&&r.width>40&&r.height>=30&&r.height<=100&&r.y>250&&r.y<640){{
          if(!best||r.width>best.w) best={{cx:Math.round(r.x+r.width/2),cy:Math.round(r.y+r.height/2),w:Math.round(r.width),t:t.slice(0,60)}};
        }}
      }}
      return best;
    """)
    if not row:
        out["error"] = f"recipient @{handle} not in dropdown"
        out["shot"] = capture_screenshot(f"/tmp/venmo_{label}_norow.png")
        return out
    out["matched"] = row["t"]
    expected_name = row["t"].split("@")[0].strip()
    click_at_xy(row["cx"], row["cy"]); wait(1.5)

    amt = _loc("aria", "Amount")
    if amt: _focus_type(amt, amount)
    nt = _loc("ph", "What's this for?")
    if nt: _focus_type(nt, note)
    wait(0.6)

    state = js(f"""
      const a=([...document.querySelectorAll('input')].find(e=>e.getAttribute('aria-label')==='Amount')||{{}}).value||'';
      const n=([...document.querySelectorAll('textarea')].find(e=>e.placeholder==="What's this for?")||{{}}).value||'';
      const searchInp=[...document.querySelectorAll('input')].find(e=>(e.placeholder||'')==='Business, name or @username'&&e.getBoundingClientRect().height>0);
      const name={json.dumps(expected_name)}.toLowerCase();
      const chip=[...document.querySelectorAll('*')].some(e=>{{const t=(e.textContent||'').trim().toLowerCase();const r=e.getBoundingClientRect();return t===name&&r.y<360&&r.height>0&&r.height<60;}});
      return {{a, n, searchVisible:!!searchInp, chip}};
    """)
    out["state"] = state
    out["precommit_shot"] = capture_screenshot(f"/tmp/venmo_{label}_precommit.png")

    amt_clean = re.sub(r"[^0-9.]", "", state.get("a", "") or "")
    try:
        amt_ok = abs(float(amt_clean) - float(amount)) < 0.001
    except Exception:
        amt_ok = False
    note_ok = (state.get("n", "") == note)
    # recipient committed iff a name chip is present OR the search input is gone
    recip_ok = bool(state.get("chip") or not state.get("searchVisible"))
    if not (recip_ok and amt_ok and note_ok):
        out["error"] = f"VERIFY FAILED recip_ok={recip_ok} amt_ok={amt_ok} (read '{state.get('a')}') note_ok={note_ok} (read '{state.get('n')}')"
        return out  # ABORT — nothing submitted

    rq = _btn("Request")
    if not rq:
        out["error"] = "no Request button"; return out
    click_at_xy(rq["cx"], rq["cy"]); wait(2.5)
    out["confirm_shot"] = capture_screenshot(f"/tmp/venmo_{label}_confirm.png")
    out["confirm_buttons"] = js("""
      return [...document.querySelectorAll('button,[role=button]')]
        .map(e=>(e.textContent||'').trim()).filter(t=>t && t.length<30).slice(0,12);
    """)

    if do_confirm:
        cf = _btn("Confirm")
        if not cf:
            out["error"] = "Request clicked but no 'Confirm' button found (NOT finalized)"
            return out
        click_at_xy(cf["cx"], cf["cy"]); wait(3.0)
        out["after_url"] = (page_info() or {}).get("url")
        out["done_shot"] = capture_screenshot(f"/tmp/venmo_{label}_done.png")
        out["status"] = "submitted"
    else:
        out["status"] = "awaiting_confirm"
    return out


def send_batch(items, do_confirm=True):
    res = []
    for it in items:
        try:
            r = send_one(it, do_confirm=do_confirm)
        except Exception as e:
            r = {"label": it.get("label"), "error": repr(e)}
        print(f"[venmo] {r.get('label')}: {r.get('status') or r.get('error')}")
        res.append(r)
    print("RESULT:", json.dumps(res, indent=1))
    return res
