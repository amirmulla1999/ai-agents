// Fills an application form page by page, the way you would: fill what HireFinch is sure about, ask
// HireFinch about the required questions it could not answer, show you any AI-drafted answer to edit or
// reject, then click Next only when the page is complete, until the page with the Submit button.
// It never submits: background.js decides that, and never for a form holding AI-drafted answers.
// No Chrome APIs here: `io` does the page and server work, so the steps can be tested on their own.
"use strict";

export const MAX_PAGES = 8;

function merge(first, second) {
  return {
    ...second,
    filled: [...first.filled, ...second.filled],
    resume: first.resume || second.resume,
    resume_field: first.resume_field || second.resume_field,
    skipped_sensitive: first.skipped_sensitive + second.skipped_sensitive,
  };
}

/** Answers for this page's open questions: profile answers straight away, AI drafts only once you approve them. */
export async function answerOpen(io, report, notes) {
  if (!report.open || !report.open.length) return { answers: [], drafted: false };
  let replies = [];
  try {
    replies = await io.ask(report.open);
  } catch (e) {
    notes.push(`HireFinch could not suggest answers: ${e.message}`);
    return { answers: [], drafted: false };
  }
  const known = replies.filter((r) => r.answer && !r.drafted).map(({ question, answer }) => ({ question, answer }));
  const drafts = replies.filter((r) => r.answer && r.drafted);
  let approved = [];
  if (drafts.length) {
    approved = (await io.approve(drafts)) || [];
    if (approved.length) {
      try {
        await io.save(approved);
      } catch {
        // Saving only keeps them for next time; the form still gets them.
      }
    } else {
      notes.push("You skipped the suggested answers.");
    }
  }
  return { answers: [...known, ...approved], drafted: approved.length > 0 };
}

/**
 * Fill every page. `step` false: only the page that is open now (no Next clicks).
 * Returns { report, verdict: {ready, final, reasons}, drafted, pages, notes }.
 */
export async function fillPages(io, data, { step = true, maxPages = MAX_PAGES } = {}) {
  let drafted = false;
  let filledBefore = 0;
  const notes = [];
  for (let page = 1; ; page++) {
    let report = await io.fill(data);
    const extra = await answerOpen(io, report, notes);
    if (extra.answers.length) {
      data = { ...data, answers: [...(data.answers || []), ...extra.answers] };
      report = merge(report, await io.fill(data)); // fills only what is still empty
    }
    drafted = drafted || extra.drafted;
    const verdict = await io.assess(report);
    const total = { ...report, filled_total: filledBefore + report.filled.length };
    if (!verdict.ready || verdict.final || !step) return { report: total, verdict, drafted, pages: page, notes };
    if (page >= maxPages) {
      return { report: total, verdict: { ready: false, final: false, reasons: [`the form has more than ${maxPages} pages`] }, drafted, pages: page, notes };
    }
    filledBefore += report.filled.length;
    await io.progress(page, report.filled.length);
    const before = await io.signature();
    if (!(await io.next(before))) {
      return { report: total, verdict: { ready: false, final: false, reasons: ["the next page of the form did not open"] }, drafted, pages: page, notes };
    }
  }
}
