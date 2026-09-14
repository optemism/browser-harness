"""Venmo web Pay/Request flow — drive in ONE browser-harness session.

Usage (inside a browser-harness invocation, helpers are globals):

    exec(open(".../domain-skills/venmo/flow.py").read())
    send_batch([
        {"label": "andy", "handle": "notandycai", "amount": 300, "note": "TechSaaS/gst-..."},
        ...
    ])

Safety gates (a request is submitted ONLY if ALL hold):
  1. The recipient dropdown has a row whose text contains "@<handle>".
  2. The recipient is actually COMMITTED (the To search input is gone).
  3. After fill, the Amount field reads back == requested amount.
  4. After fill, the note textarea reads back == requested note (exact).
  5. The final green button's own label names the amount AND is the Request
     (not Pay) variant — Venmo prints "Request $X.00 from <Name>" on it.
On any mismatch the item is ABORTED before submit (no money requested) and a
screenshot is saved. Never clicks "Pay" or "Pay without confirming".

After submit, send_one VERIFIES the request exists by finding its note token on
/incomplete. status == "submitted" means verified; "submitted_unverified" means
the click went through but the note was not found (check by hand).

── Hard-won gotchas (2026-09-13 session, ~2h lost to these) ──

  1. CLICKS SILENTLY NO-OP unless Chrome is frontmost AND the tab is activated.
     Every field stays empty, the dropdown never opens, and it looks exactly
     like "the handle is invalid". ensure_foreground() below fixes it; it is
     called automatically by send_one. Diagnose with document.activeElement
     after a click — if it is BODY, the click never landed.
  2. There is NO "Confirm" button on the current UI. A zero-size (0x0) element
     with that text still exists in the DOM, so the old code "found" it,
     clicked nothing, and reported success while sending nothing. The real
     control is a green button labelled "Request $X.00 from <Name>". Every
     button lookup here therefore requires width>40 and height>20.
  3. Submitting is TWO clicks: compose "Request" opens a confirm screen, and
     the green amount-bearing button on that screen is what actually sends.
  4. The old "recipient committed" check looked for a small element whose text
     is just the person's name. The dropdown ROW contains exactly that, so it
     passed while the dropdown was still open. The reliable signal is the To
     search input disappearing.
  5. DPR can be 2.5; screenshots are device px, click_at_xy is CSS px → always
     drive off getBoundingClientRect (CSS px), never image pixels.
  6. account.venmo.com/transactions is NOT a path — Venmo reads it as a
     username and serves a stranger's profile. The activity list is
     account.venmo.com/ and pending requests are account.venmo.com/incomplete.
  7. Venmo logs out often. If /pay redirects to id.venmo.com/signin, stop and
     hand the login to the user. Never type credentials or 2FA codes.
"""
import json, re, subprocess

PAY_URL = "https://account.venmo.com/pay"
INCOMPLETE_URL = "https://account.venmo.com/incomplete"


def ensure_foreground():
    """Bring Chrome to front and activate a real tab.

    Without this, click_at_xy dispatches into a background target and nothing
    focuses — the single most expensive failure mode in this flow (gotcha 1).
    """
    try:
        subprocess.run(["osascript", "-e",
                        'tell application "Google Chrome" to activate'], timeout=15)
    except Exception as e:
        print(f"[venmo] chrome activate failed (continuing): {e!r}")
    try:
        tabs = list_tabs()
        if tabs:
            switch_tab(tabs[0]["targetId"])
            wait(1.0)
    except Exception as e:
        print(f"[venmo] switch_tab failed (continuing): {e!r}")


def _jsf(src, **kw):
    for k, v in kw.items():
        src = src.replace("__" + k + "__", json.dumps(v))
    return js(src)


def _visible_btn(label):
    """Center (CSS px) of a VISIBLE button whose trimmed text == label.

    The size floor is load-bearing: a 0x0 "Confirm" ghost lives in the DOM.
    """
    return _jsf("""
      for(const e of document.querySelectorAll('button,[role=button]')){
        if((e.textContent||'').trim()===__l__){
          const r=e.getBoundingClientRect();
          if(r.width>40&&r.height>20)
            return {cx:Math.round(r.x+r.width/2), cy:Math.round(r.y+r.height/2)};
        }
      }
      return null;
    """, l=label)


def _loc(kind, match):
    """Center (CSS px) of the first input/textarea whose aria-label (kind='aria')
    or placeholder (kind='ph') equals `match`."""
    return _jsf("""
    const kind=__k__, m=__m__;
    const el=[...document.querySelectorAll('input,textarea')].find(e=>{
      const v = kind==='aria' ? (e.getAttribute('aria-label')||'') : (e.placeholder||'');
      return v===m;
    });
    if(!el) return null;
    const r=el.getBoundingClientRect();
    return {cx:Math.round(r.x+r.width/2), cy:Math.round(r.y+r.height/2)};
    """, k=kind, m=match)


def _click_and_verify_focus(loc, expect_ph=None, expect_aria=None):
    """Click, then assert focus actually moved. Retries once via el.focus()."""
    click_at_xy(loc["cx"], loc["cy"]); wait(0.5)
    ok = _jsf("""
      const a=document.activeElement; if(!a) return false;
      if(__ph__) return (a.placeholder||'')===__ph__;
      if(__ar__) return (a.getAttribute('aria-label')||'')===__ar__;
      return a.tagName==='INPUT'||a.tagName==='TEXTAREA';
    """, ph=expect_ph, ar=expect_aria)
    if not ok:
        _jsf("""
          const el=[...document.querySelectorAll('input,textarea')].find(e=>
            (__ph__ && (e.placeholder||'')===__ph__) ||
            (__ar__ && (e.getAttribute('aria-label')||'')===__ar__));
          if(el) el.focus();
          return !!el;
        """, ph=expect_ph, ar=expect_aria)
        wait(0.3)
    return ok


def _fill(loc, text, expect_ph=None, expect_aria=None):
    _click_and_verify_focus(loc, expect_ph, expect_aria)
    press_key("a", modifiers=4)  # Cmd+A select-all (clear)
    wait(0.2)
    type_text(text); wait(0.6)


def is_logged_out():
    info = page_info() or {}
    return "id.venmo.com" in (info.get("url") or "")


def verify_sent(note):
    """True when a pending request carrying `note` is listed on /incomplete."""
    goto_url(INCOMPLETE_URL); wait_for_load(); wait(4)
    return bool(_jsf("return (document.body.innerText||'').includes(__n__);", n=note))


def send_one(item, do_confirm=True, verify=True):
    handle = item["handle"].lstrip("@")
    amount = str(item["amount"])
    note = item["note"]
    label = item.get("label", handle)
    out = {"label": label, "handle": handle, "amount": amount}

    ensure_foreground()
    goto_url(PAY_URL); wait_for_load(); wait(2.5)
    if is_logged_out():
        out["error"] = "LOGGED OUT — hand the login to the user, never type credentials"
        return out

    to = _loc("ph", "Business, name or @username")
    if not to:
        out["error"] = "no To field"; return out
    _fill(to, handle, expect_ph="Business, name or @username")
    wait(4.0)  # search is debounced; the dropdown is slow

    # Widest qualifying row = the full clickable result. The results container
    # carries the "People/Business/Charities" tab text (>45 chars) and is not it.
    row = _jsf("""
      const want=('@'+__h__).toLowerCase();
      let best=null;
      for(const e of document.querySelectorAll('div,li,button,a,[role=option]')){
        const t=(e.textContent||'').trim(); const r=e.getBoundingClientRect();
        if(t.toLowerCase().includes(want)&&t.length<45&&r.width>40&&r.height>=30&&r.height<=100){
          if(!best||r.width>best.w)
            best={cx:Math.round(r.x+r.width/2),cy:Math.round(r.y+r.height/2),w:Math.round(r.width),t:t.slice(0,60)};
        }
      }
      return best;
    """, h=handle)
    if not row:
        out["error"] = f"recipient @{handle} not in dropdown"
        out["hint"] = "if EVERY handle misses, clicks are not landing — see ensure_foreground"
        out["shot"] = capture_screenshot(f"/tmp/venmo_{label}_norow.png")
        return out
    out["matched"] = row["t"]
    click_at_xy(row["cx"], row["cy"]); wait(2.0)

    amt = _loc("aria", "Amount")
    if amt: _fill(amt, amount, expect_aria="Amount")
    nt = _loc("ph", "What's this for?")
    if nt: _fill(nt, note, expect_ph="What's this for?")
    wait(0.5)

    state = _jsf("""
      const a=([...document.querySelectorAll('input')].find(e=>e.getAttribute('aria-label')==='Amount')||{}).value||'';
      const n=([...document.querySelectorAll('textarea')].find(e=>e.placeholder==="What's this for?")||{}).value||'';
      const to=[...document.querySelectorAll('input')].find(e=>(e.placeholder||'')==='Business, name or @username');
      // Recipient is committed iff the search input is GONE. Do not look for a
      // small element holding the name — the dropdown row contains one.
      return {a, n, committed: !(to && to.getBoundingClientRect().height>0)};
    """)
    out["state"] = state
    out["precommit_shot"] = capture_screenshot(f"/tmp/venmo_{label}_precommit.png")

    amt_clean = re.sub(r"[^0-9.]", "", state.get("a", "") or "")
    try:
        amt_ok = abs(float(amt_clean) - float(amount)) < 0.001
    except Exception:
        amt_ok = False
    note_ok = (state.get("n", "") == note)
    recip_ok = bool(state.get("committed"))
    if not (recip_ok and amt_ok and note_ok):
        out["error"] = (f"VERIFY FAILED recip_ok={recip_ok} amt_ok={amt_ok} "
                        f"(read '{state.get('a')}') note_ok={note_ok} (read '{state.get('n')}')")
        return out  # ABORT — nothing submitted

    # Step 1 of 2: compose "Request" opens the confirm screen.
    rq = _visible_btn("Request")
    if not rq:
        out["error"] = "no compose Request button"; return out
    click_at_xy(rq["cx"], rq["cy"]); wait(3.0)

    # Step 2 of 2: the green button NAMES the amount — it is the last gate.
    green = _jsf("""
      const re_=new RegExp('^Request \\\\$'+__amt__+'(\\\\.00)? from ');
      for(const e of document.querySelectorAll('button,[role=button]')){
        const t=(e.textContent||'').trim();
        if(re_.test(t)){
          const r=e.getBoundingClientRect();
          if(r.width>40&&r.height>20)
            return {cx:Math.round(r.x+r.width/2),cy:Math.round(r.y+r.height/2),t};
        }
      }
      return null;
    """, amt=amount)
    if not green:
        out["error"] = f"confirm button 'Request ${amount}.00 from …' not found (NOT finalized)"
        out["shot"] = capture_screenshot(f"/tmp/venmo_{label}_noconfirm.png")
        return out
    out["confirm_label"] = green["t"]

    if not do_confirm:
        out["status"] = "awaiting_confirm"
        return out

    click_at_xy(green["cx"], green["cy"]); wait(5.0)
    out["after_url"] = (page_info() or {}).get("url")
    out["done_shot"] = capture_screenshot(f"/tmp/venmo_{label}_done.png")
    out["status"] = "submitted"

    if verify:
        out["verified"] = verify_sent(note)
        if not out["verified"]:
            # Absence here is not proof: the payer may have paid it already, which
            # moves it off /incomplete. Flag rather than assert it failed.
            out["status"] = "submitted_unverified"
    return out


def send_batch(items, do_confirm=True, verify=True):
    res = []
    for it in items:
        try:
            r = send_one(it, do_confirm=do_confirm, verify=verify)
        except Exception as e:
            r = {"label": it.get("label"), "error": repr(e)}
        print(f"[venmo] {r.get('label')}: {r.get('status') or r.get('error')}"
              f"{' | ' + r.get('confirm_label', '') if r.get('confirm_label') else ''}")
        res.append(r)
    print("RESULT:", json.dumps(res, indent=1, default=str))
    return res
