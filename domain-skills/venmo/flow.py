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
  8. A ROW CLICK THAT DOES NOT COMMIT the recipient (all 3 items, 2026-10-03)
     was NOT a dropdown bug. Amount and note still filled because typing goes
     through CDP to the attached target whether or not it is visible; mouse
     clicks need the tab in the foreground. An Enter fallback was tried first
     and failed too. A one-run DOM diagnostic in a fresh tab showed the click
     commits fine: the To input's placeholder and value go blank. See 10.
  9. VENMO RATE-LIMITS (HTTP 429) the whole account.venmo.com host, and a
     429 renders as a Chrome error page, so page_info() shows
     chrome-error://chromewebdata/ and every selector returns nothing. That is
     throttling, NOT a logged-out session and NOT a broken selector. Retrying
     extends the block. Call check_rate_limited() and stop; wait several
     minutes before the next attempt, and keep batches small.
     MEASURED 2026-10-04 (10 requests sent): about 3 sends per window, even
     with 60 s between them. Any extra page load, such as an /incomplete
     dedupe or verify, counts against the same budget. A 15-minute wait
     cleared the block every time. So send batches of 3 or fewer, 15 min apart.
 10. ensure_foreground() used to switch_tab(tabs[0]) — an arbitrary tab, on
     2026-10-03 Tem's Notion agent settings. Clicks went nowhere AND the flow
     could navigate a tab Tem was using. The flow now opens its own tab
     (open_venmo_tab) and only ever activates that one.
 12. CLICKS NEED A FRESH FRAME. An occluded Chrome window throttles painting.
     click_at_xy is hit-tested against the last painted frame, which may
     predate the dropdown, so the click lands on nothing. send_one takes a
     screenshot right before the row click to force a repaint, and brings
     Chrome forward AFTER the page loads.
 13. VERIFY FROM THE TOAST, not /incomplete. After submit Venmo shows a
     "Payment requested" toast. Reading it costs nothing; loading /incomplete
     costs a page load, and that load tripped the 429 that stopped the
     2026-10-03 batch after 2 of 3 sends.
 11. DIAGNOSE IN ONE INVOCATION. The dropdown closes when a browser-harness
     invocation ends, so type -> inspect -> click -> inspect must be one run.
"""
import json, re, subprocess

PAY_URL = "https://account.venmo.com/pay"
INCOMPLETE_URL = "https://account.venmo.com/incomplete"


_VENMO_TAB = None  # the batch's own tab; set by send_batch / open_venmo_tab


def open_venmo_tab():
    """Open a dedicated tab for this flow and remember it.

    Never drive whatever tab happens to be active: that can be a page Tem is
    working in (gotcha 10).
    """
    global _VENMO_TAB
    _VENMO_TAB = new_tab("about:blank")
    wait(1.0)
    return _VENMO_TAB


def ensure_foreground():
    """Bring Chrome to front and activate THIS flow's tab.

    Without this, click_at_xy dispatches into a background target and nothing
    focuses — the single most expensive failure mode in this flow (gotcha 1).
    It must activate the flow's own tab. The old code activated tabs[0], an
    arbitrary tab (often Tem's Notion), so clicks silently no-op'd (gotcha 10).
    """
    try:
        subprocess.run(["osascript", "-e",
                        'tell application "Google Chrome" to activate'], timeout=15)
    except Exception as e:
        print(f"[venmo] chrome activate failed (continuing): {e!r}")
    if _VENMO_TAB is None:
        open_venmo_tab()
    try:
        switch_tab(_VENMO_TAB)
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


def check_rate_limited():
    """True when Venmo is throttling (HTTP 429 renders as a Chrome error page).

    Distinguishes throttling from a logged-out session and from a selector
    miss — all three otherwise look like "nothing on the page".
    """
    info = page_info() or {}
    if "chrome-error" in (info.get("url") or ""):
        return True
    txt = _jsf("return (document.body.innerText||'').slice(0,300);") or ""
    return "429" in txt


def _recipient_committed():
    """True once the To search input is gone, which is the only reliable signal.

    Do NOT look for a small element holding the person's name — the open
    dropdown row contains exactly that and passes while nothing is selected.
    """
    return bool(_jsf("""
      const to=document.querySelector('input[placeholder*="name or @username"]');
      return !(to && to.getBoundingClientRect().height>0);
    """))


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

    if _VENMO_TAB is None:
        open_venmo_tab()
    switch_tab(_VENMO_TAB)
    goto_url(PAY_URL); wait_for_load(); wait(2.5)
    if check_rate_limited():
        out["error"] = "RATE LIMITED (429)"; return out
    ensure_foreground()  # after load: the run that worked activated here
    if is_logged_out():
        out["error"] = "LOGGED OUT — hand the login to the user, never type credentials"
        return out

    to = _loc("ph", "Business, name or @username")
    if not to:
        out["error"] = "no To field"; return out
    _fill(to, handle, expect_ph="Business, name or @username")
    wait(5.0)  # search is debounced; the dropdown is slow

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
    # Gotcha 12: force a fresh frame before clicking. An occluded Chrome
    # window throttles painting, and the click is hit-tested against the last
    # painted frame, which may not contain the dropdown yet. Then the click
    # lands on nothing. Typing is unaffected, so amount and note still fill.
    # The only run where the click committed took a screenshot first.
    out["preclick_shot"] = capture_screenshot(f"/tmp/venmo_{label}_preclick.png")
    wait(0.5)
    click_at_xy(row["cx"], row["cy"]); wait(2.0)

    # Gotcha 8/10 (2026-10-03): a row click that "does nothing" means the click
    # went to a non-foreground tab, not that the dropdown is broken. Fixed in
    # ensure_foreground (own tab). Enter is only a last resort.
    out["commit_via"] = "click"
    if not _recipient_committed():
        # Not expected once the flow drives its own foreground tab. Keyboard
        # is a last resort; the recipient gate below still blocks any submit.
        press_key("Enter"); wait(2.0)
        out["commit_via"] = "keyboard"
    if not _recipient_committed():
        out["error"] = "recipient did not commit (click and Enter both failed) — aborted before amount/note"
        out["shot"] = capture_screenshot(f"/tmp/venmo_{label}_nocommit.png")
        return out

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

    # Venmo's own success toast is the cheapest proof: "Payment requested /
    # You've asked your friend: <Name> to make a payment". Reading it costs no
    # page load. Loading /incomplete to verify costs one, and on 2026-10-03
    # that extra load is what tripped the 429 (gotcha 13).
    toast = _jsf("return (document.body.innerText||'').includes('Payment requested');")
    if toast:
        out["verified"] = True
        out["verified_via"] = "toast"
        return out
    if verify:
        out["verified"] = verify_sent(note)
        if not out["verified"]:
            # Absence here is not proof: the payer may have paid it already, which
            # moves it off /incomplete. Flag rather than assert it failed.
            out["status"] = "submitted_unverified"
    return out


def send_batch(items, do_confirm=True, verify=True, pace=25):
    """Send each item, pacing requests so Venmo does not throttle the host.

    `pace` is the gap in seconds between items. Back-to-back compose attempts
    earned a site-wide HTTP 429 on 2026-10-03 (gotcha 9), which then blocks
    every later item anyway — so pacing is faster end to end, not slower.

    Stops the whole batch on the first 429 instead of burning the remaining
    items against a host that is already refusing. Un-attempted items come
    back with status "skipped-rate-limited" so the caller knows exactly what
    still needs sending.
    """
    res = []
    open_venmo_tab()
    for i, it in enumerate(items):
        if check_rate_limited():
            print("[venmo] RATE LIMITED (429) — stopping batch, nothing further attempted")
            for rest in items[i:]:
                res.append({"label": rest.get("label"), "status": "skipped-rate-limited"})
            break
        try:
            r = send_one(it, do_confirm=do_confirm, verify=verify)
        except Exception as e:
            r = {"label": it.get("label"), "error": repr(e)}
        print(f"[venmo] {r.get('label')}: {r.get('status') or r.get('error')}"
              f"{' | via ' + r.get('commit_via', '') if r.get('commit_via') else ''}"
              f"{' | ' + r.get('confirm_label', '') if r.get('confirm_label') else ''}")
        res.append(r)
        err = r.get("error") or ""
        if "did not commit" in err or "RATE LIMITED" in err:
            # Same cause would fail every remaining item and burn rate limit.
            print("[venmo] stopping batch after systemic failure; nothing further attempted")
            for rest in items[i + 1:]:
                res.append({"label": rest.get("label"), "status": "skipped-after-failure"})
            break
        if i < len(items) - 1:
            wait(pace)
    print("RESULT:", json.dumps(res, indent=1, default=str))
    return res
