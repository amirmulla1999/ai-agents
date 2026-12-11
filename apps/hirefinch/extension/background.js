// Auto-apply. Runs only for a tab you opened with "Auto-apply" in HireFinch: that link carries a
// short-lived signed ticket for one application. It fills the form, page by page when the form has
// several (lib/flow.js), and submits only when the form is certain (every required field filled,
// resume attached, no CAPTCHA, no sign-in, one Submit button, no AI-drafted answer), after a 5-second
// countdown you can cancel. It records the application only when the employer's confirmation page
// appears; HireFinch then emails you.
import { call, getSettings } from "./lib/api.js";
import { answerOpen, fillPages } from "./lib/flow.js";

const MARK = "#hirefinch-apply=";
const SCRIPTS = ["lib/matcher.js", "lib/fill.js", "lib/auto.js"];
const running = new Set(); // tabs with an Auto-apply in progress

async function inject(tabId) {
  await chrome.scripting.executeScript({ target: { tabId }, files: SCRIPTS });
}

async function run(tabId, func, ...args) {
  const [result] = await chrome.scripting.executeScript({ target: { tabId }, func, args });
  return result ? result.result : undefined;
}

function banner(tabId, lines, tone) {
  return run(tabId, (l, t) => globalThis.HireFinchAuto.banner(l, t), lines, tone).catch(() => undefined);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** The page and server work lib/flow.js needs, for one tab. */
function pageIO(tabId, data) {
  const title = `${data.job.title} at ${data.job.company}`;
  return {
    fill: async (d) => {
      await inject(tabId);
      return run(tabId, (x) => globalThis.__hireFinchFill(x), d);
    },
    assess: (report) => run(tabId, (r) => globalThis.HireFinchAuto.assessStep(r, r.resume_field), report),
    ask: async (questions) => (await call(`/applications/${data.application_id}/questions`, { method: "POST", body: { questions } })).answers,
    approve: (items) => run(tabId, (i, t) => globalThis.HireFinchAuto.approve(i, t), items, title),
    save: (answers) => call(`/applications/${data.application_id}/answers`, { method: "POST", body: { answers } }),
    progress: (page, filled) => banner(tabId, [`Page ${page} done`, `${filled} field${filled === 1 ? "" : "s"} filled. Going to the next page…`], "info"),
    signature: () => run(tabId, () => globalThis.HireFinchAuto.pageSignature()),
    next: async (before) => {
      if (!(await run(tabId, () => globalThis.HireFinchAuto.clickNext()))) return false;
      for (let i = 0; i < 20; i++) { // up to 20 seconds for the next page to appear
        await sleep(1000);
        try {
          await inject(tabId);
          const now = await run(tabId, () => (document.readyState === "complete" ? globalThis.HireFinchAuto.pageSignature() : null));
          if (now && now !== before) {
            await sleep(800); // let the page finish drawing its fields
            return true;
          }
        } catch {
          // mid-navigation
        }
      }
      return false;
    },
  };
}

/** Fill (page by page), check, count down, submit, then watch for the confirmation page. */
export async function submitAndWatch(tabId, data, { automatic }) {
  const { autoSubmit = true } = await chrome.storage.local.get("autoSubmit");
  const { report, verdict, drafted, pages, notes } = await fillPages(pageIO(tabId, data), data, { step: autoSubmit });
  const title = `${data.job.title} at ${data.job.company}`;
  const reasons = drafted && verdict.ready ? ["it holds answers drafted by AI: read them, then submit it yourself"] : verdict.reasons;
  if (!autoSubmit || !verdict.ready || drafted || !verdict.final) {
    const filled = report.filled_total ?? report.filled.length;
    await banner(tabId, [
      `HireFinch filled ${filled} field${filled === 1 ? "" : "s"}${pages > 1 ? ` over ${pages} pages` : ""}${report.resume ? " and attached your resume" : ""}`,
      ...(autoSubmit ? reasons.map((r) => `Not submitted: ${r}.`) : ["Automatic submit is off in the extension settings."]),
      ...notes,
      ...report.left.slice(0, 5).map((l) => `• ${l}`),
      "Finish the form, submit it, then click the extension → I submitted it.",
    ], "warn");
    return { submitted: false, report, reasons: autoSubmit ? reasons : ["automatic submit is off"] };
  }
  const go = await run(tabId, (t) => globalThis.HireFinchAuto.countdown(5, t), title);
  if (!go) return { submitted: false, report, reasons: ["cancelled by you"] };
  // Check again just before clicking: the page may have changed during the countdown.
  const again = await run(tabId, () => ({ captcha: globalThis.HireFinchAuto.captchaShowing(), errors: globalThis.HireFinchAuto.errorsShowing() }));
  if (!again || again.captcha || again.errors) {
    const why = again && again.captcha ? "the form now shows a CAPTCHA" : "the form now shows an error";
    await banner(tabId, ["Not submitted", `${why}.`, "Finish it yourself, then use the extension → I submitted it."], "warn");
    return { submitted: false, report, reasons: [why] };
  }
  const clicked = await run(tabId, () => globalThis.HireFinchAuto.clickSubmit());
  if (!clicked) return { submitted: false, report, reasons: ["the Submit button disappeared"] };

  // Watch for up to 45 seconds, across the page change most forms make after submitting.
  for (let i = 0; i < 22; i++) {
    await new Promise((r) => setTimeout(r, 2000));
    let state;
    try {
      await inject(tabId);
      state = await run(tabId, () => ({
        confirmation: globalThis.HireFinchAuto.confirmation(),
        captcha: globalThis.HireFinchAuto.captchaShowing(),
        errors: globalThis.HireFinchAuto.errorsShowing(),
      }));
    } catch {
      continue; // mid-navigation
    }
    if (!state) continue;
    if (state.confirmation) {
      try {
        await call(`/applications/${data.application_id}/applied`, { method: "POST", body: { confirmation_page: state.confirmation, automatic } });
        await banner(tabId, ["Applied ✓", title, "Recorded in HireFinch; a confirmation email is on its way to you."], "ok");
      } catch (e) {
        await banner(tabId, ["Submitted, but not recorded", e.message, "Open the extension and click I submitted it."], "warn");
      }
      return { submitted: true, confirmed: true };
    }
    if (state.captcha) {
      await banner(tabId, ["The site asks for a CAPTCHA", "Solve it and submit; then click the extension → I submitted it."], "warn");
      return { submitted: false, reasons: ["CAPTCHA after submit"] };
    }
    if (state.errors && i >= 1) {
      await banner(tabId, ["The form did not go through", "It shows an error: fix it and submit, then click the extension → I submitted it."], "warn");
      return { submitted: false, reasons: ["form error after submit"] };
    }
  }
  await banner(tabId, ["Submitted, but no confirmation was seen", "Check the page or your email. If it went through, click the extension → I submitted it."], "warn");
  return { submitted: true, confirmed: false };
}

async function autoApply(tabId, url) {
  const ticket = decodeURIComponent(url.slice(url.indexOf(MARK) + MARK.length)).split("&")[0];
  const clean = url.slice(0, url.indexOf(MARK));
  // Drop the ticket from the address bar so a reload does not start again.
  await chrome.scripting.executeScript({ target: { tabId }, func: () => history.replaceState(null, "", location.href.split("#hirefinch-apply=")[0]) }).catch(() => undefined);
  let data;
  try {
    data = await call(`/ticket?t=${encodeURIComponent(ticket)}&url=${encodeURIComponent(clean)}`);
  } catch (e) {
    await inject(tabId).catch(() => undefined);
    await banner(tabId, ["HireFinch could not auto-apply", e.message], "warn");
    return;
  }
  await submitAndWatch(tabId, data, { automatic: true });
}

chrome.tabs.onUpdated.addListener(async (tabId, info, tab) => {
  if (info.status !== "complete" || !tab.url || !tab.url.includes(MARK) || running.has(tabId)) return;
  const { server, token } = await getSettings();
  if (!server || !token) return;
  const origin = new URL(tab.url).origin + "/*";
  if (!(await chrome.permissions.contains({ origins: [origin] }))) {
    chrome.action.setBadgeText({ tabId, text: "!" });
    chrome.action.setTitle({ tabId, title: "Allow Auto-apply for this site in the extension settings, or click Fill this form." });
    return;
  }
  running.add(tabId);
  try {
    await autoApply(tabId, tab.url);
  } finally {
    running.delete(tabId);
  }
});

/** "Suggest answers" after a manual fill: profile answers and approved AI drafts are filled (every frame), never submitted. */
async function suggestAnswers(tabId, data, open) {
  await inject(tabId); // the approval panel lives in the top page
  const notes = [];
  const { answers } = await answerOpen(pageIO(tabId, data), { open }, notes);
  if (!answers.length) return { filled: 0, notes };
  const withAnswers = { ...data, answers: [...(data.answers || []), ...answers] };
  await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, files: ["lib/matcher.js", "lib/fill.js"] });
  const results = await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, func: (d) => globalThis.__hireFinchFill(d), args: [withAnswers] });
  const reports = results.map((r) => r.result).filter(Boolean);
  return { filled: reports.reduce((n, r) => n + r.filled.length, 0), left: [...new Set(reports.flatMap((r) => r.left))], notes };
}

// The popup's "Fill this form" hands over here, so watching continues if the popup closes.
chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  if (msg && msg.type === "suggest-answers" && !running.has(msg.tabId)) {
    running.add(msg.tabId);
    suggestAnswers(msg.tabId, msg.data, msg.open)
      .then(reply, (e) => reply({ filled: 0, error: e.message }))
      .finally(() => running.delete(msg.tabId));
    return true; // async reply
  }
  if (msg && msg.type === "fill-and-submit" && !running.has(msg.tabId)) {
    running.add(msg.tabId);
    submitAndWatch(msg.tabId, msg.data, { automatic: false })
      .then(reply, (e) => reply({ submitted: false, reasons: [e.message] }))
      .finally(() => running.delete(msg.tabId));
    return true; // async reply
  }
  return false;
});

// The HireFinch site (see externally_connectable) can ask whether the extension is installed, and
// offer a key with "Connect extension". Any trycloudflare.com page can send these, so an offered key
// is only parked here: it is saved after you confirm the address on the extension's settings page.
chrome.runtime.onMessageExternal.addListener((msg, sender, reply) => {
  const server = sender.origin;
  if (msg && msg.type === "ping") {
    getSettings().then((s) => reply({ installed: true, version: chrome.runtime.getManifest().version, connected: !!s.token && s.server === server }));
    return true;
  }
  if (msg && msg.type === "connect" && /^jae_[\w-]{20,}$/.test(msg.token || "") && server) {
    chrome.storage.session
      .set({ pending: { server, token: msg.token } })
      .then(() => chrome.runtime.openOptionsPage())
      .then(() => reply({ opened: true }), () => reply({ opened: false }));
    return true;
  }
  return false;
});
