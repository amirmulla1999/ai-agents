// Multi-page forms, open questions and AI-drafted answers (extension/lib/flow.js, auto.js, fill.js).
import { beforeAll, describe, expect, it, vi } from "vitest";
import "../../../extension/lib/matcher.js";
import "../../../extension/lib/fill.js";
import "../../../extension/lib/auto.js";
// @ts-expect-error plain JS module without types
import { fillPages } from "../../../extension/lib/flow.js";

type Report = { filled: string[]; left: string[]; open: { question: string; kind: string; options: string[] }[]; resume: boolean; resume_field: boolean; skipped_sensitive: number };
const A = (globalThis as unknown as { HireFinchAuto: Record<string, (...a: unknown[]) => unknown> }).HireFinchAuto;
const F = (globalThis as unknown as { HireFinchFill: { fill: (d: unknown, doc?: Document) => Report } }).HireFinchFill;

beforeAll(() => {
  Element.prototype.getBoundingClientRect = function () {
    const hidden = getComputedStyle(this as Element).display === "none";
    return { width: hidden ? 0 : 100, height: hidden ? 0 : 20, top: 0, left: 0, right: 100, bottom: 20, x: 0, y: 0, toJSON: () => ({}) } as DOMRect;
  };
});

const page = (over: Partial<Report> = {}): Report => ({ filled: ["Email"], left: [], open: [], resume: false, resume_field: false, skipped_sensitive: 0, ...over });

function fakeIO(pages: { first: Report; second?: Report; verdict: { ready: boolean; final: boolean; reasons: string[] } }[], replies: unknown[] = []) {
  let i = 0;
  let filledOnPage = 0;
  const io = {
    fill: vi.fn(async () => {
      const p = pages[i];
      return filledOnPage++ === 0 ? p.first : p.second ?? p.first;
    }),
    assess: vi.fn(async () => pages[i].verdict),
    ask: vi.fn(async () => replies),
    approve: vi.fn(async (items: { question: string; answer: string }[]) => items),
    save: vi.fn(async () => ({})),
    progress: vi.fn(async () => undefined),
    signature: vi.fn(async () => `page-${i}`),
    next: vi.fn(async () => {
      i += 1;
      filledOnPage = 0;
      return true;
    }),
  };
  return io;
}

const READY_NEXT = { ready: true, final: false, reasons: [] };
const READY_FINAL = { ready: true, final: true, reasons: [] };

describe("filling a form page by page", () => {
  it("clicks Next on complete pages until the page with the Submit button", async () => {
    const io = fakeIO([{ first: page(), verdict: READY_NEXT }, { first: page({ filled: ["Phone", "City"] }), verdict: READY_NEXT }, { first: page(), verdict: READY_FINAL }]);
    const out = await fillPages(io, { answers: [] });
    expect(out.pages).toBe(3);
    expect(out.verdict.final).toBe(true);
    expect(out.drafted).toBe(false);
    expect(out.report.filled_total).toBe(4);
    expect(io.next).toHaveBeenCalledTimes(2);
  });

  it("stops on a page that is not complete, and never clicks Next past it", async () => {
    const io = fakeIO([{ first: page({ left: ["Salary"] }), verdict: { ready: false, final: false, reasons: ["1 field still need you"] } }]);
    const out = await fillPages(io, { answers: [] });
    expect(out.verdict.ready).toBe(false);
    expect(io.next).not.toHaveBeenCalled();
  });

  it("does not step when told to fill only this page, and gives up after the page limit", async () => {
    expect((await fillPages(fakeIO([{ first: page(), verdict: READY_NEXT }]), { answers: [] }, { step: false })).pages).toBe(1);
    const endless = fakeIO(Array.from({ length: 5 }, () => ({ first: page(), verdict: READY_NEXT })));
    const out = await fillPages(endless, { answers: [] }, { maxPages: 3 });
    expect(out.verdict.reasons[0]).toMatch(/more than 3 pages/);
  });

  it("fills profile answers directly, and AI drafts only after you approve them", async () => {
    const open = [{ question: "Notice period", kind: "text", options: [] }, { question: "Why Acme?", kind: "textarea", options: [] }];
    const replies = [
      { question: "Notice period", answer: "60 days", drafted: false },
      { question: "Why Acme?", answer: "I build payment systems.", drafted: true },
    ];
    const io = fakeIO([{ first: page({ left: ["Notice period", "Why Acme?"], open }), second: page({ filled: ["Notice period", "Why Acme?"] }), verdict: READY_FINAL }], replies);
    const out = await fillPages(io, { answers: [{ question: "Old", answer: "x" }] });
    expect(io.approve).toHaveBeenCalledWith([replies[1]]);
    expect(io.save).toHaveBeenCalledWith([replies[1]]);
    const secondFill = (io.fill.mock.calls as unknown as [{ answers: { question: string; answer: string }[] }][])[1][0];
    expect(secondFill.answers.map((a) => a.question)).toEqual(["Old", "Notice period", "Why Acme?"]);
    expect(out.drafted).toBe(true); // background.js will not submit this form for you
  });

  it("skipping the drafts fills nothing from them", async () => {
    const open = [{ question: "Why Acme?", kind: "textarea", options: [] }];
    const io = fakeIO([{ first: page({ left: ["Why Acme?"], open }), verdict: { ready: false, final: true, reasons: ["1 field still need you"] } }],
      [{ question: "Why Acme?", answer: "Draft", drafted: true }]);
    io.approve.mockResolvedValueOnce(null as unknown as { question: string; answer: string }[]);
    const out = await fillPages(io, { answers: [] });
    expect(out.drafted).toBe(false);
    expect(io.save).not.toHaveBeenCalled();
    expect(io.fill).toHaveBeenCalledTimes(1);
    expect(out.notes).toContain("You skipped the suggested answers.");
  });
});

describe("page helpers", () => {
  it("finds the one Next button, and treats a Submit button as the last page", () => {
    document.body.innerHTML = `<form><input required value="x"></form><button>Save and Continue</button><button>Back</button>`;
    expect(A.nextButton()).not.toBeNull();
    expect(A.assessStep(page(), false)).toEqual({ ready: true, final: false, reasons: [] });
    document.body.innerHTML = `<form><input value="x"><button type="submit">Submit application</button></form>`;
    expect((A.assessStep(page(), false) as { final: boolean }).final).toBe(true);
    document.body.innerHTML = `<form><input value="x"></form><button>Next</button><button>Continue</button>`;
    expect((A.assessStep(page(), false) as { reasons: string[] }).reasons).toContain("neither a Submit nor a Next button could be identified");
  });

  it("stops at a sign-in or create-account page", () => {
    document.body.innerHTML = `<form><input type="email" value="me@example.com"><input type="password"><button>Next</button></form>`;
    expect((A.assessStep(page(), false) as { reasons: string[] }).reasons).toContain("the site asks you to sign in or create an account");
  });

  it("lists required questions it could not answer, with their options, but not contact fields", () => {
    document.body.innerHTML = `<form>
      <label for="why">Why do you want to join us?</label><textarea id="why" required></textarea>
      <label for="shift">Preferred shift</label><select id="shift" required><option value="">Choose</option><option value="d">Day</option><option value="n">Night</option></select>
      <label for="mail">Alternate email</label><input id="mail" type="email" required>
    </form>`;
    const report = F.fill({ fields: {}, answers: [], custom: {} });
    expect(report.open).toEqual([
      { question: "Why do you want to join us?", kind: "textarea", options: [] },
      { question: "Preferred shift", kind: "select", options: ["Day", "Night"] },
    ]);
  });

  it("shows drafts as editable text and returns only what you keep", async () => {
    const attach = Element.prototype.attachShadow;
    Element.prototype.attachShadow = function (init: ShadowRootInit) {
      return attach.call(this, { ...init, mode: "open" }); // the real panel is closed to the page; open it for the test
    };
    try {
      const pending = A.approve([{ question: "Why Acme?", answer: "<b>Draft</b>" }, { question: "Hobbies", answer: "Chess" }], "Engineer at Acme") as Promise<unknown>;
      const root = document.getElementById("hirefinch-banner")!.shadowRoot!;
      expect(root.querySelector("b")).toBeNull(); // nothing became markup
      const [why, hobbies] = [...root.querySelectorAll("textarea")];
      expect(why.value).toBe("<b>Draft</b>");
      why.value = "My own words";
      hobbies.value = "  ";
      [...root.querySelectorAll("button")].find((b) => b.textContent === "Fill these answers")!.click();
      expect(await pending).toEqual([{ question: "Why Acme?", answer: "My own words" }]);
      expect(document.getElementById("hirefinch-banner")).toBeNull();
    } finally {
      Element.prototype.attachShadow = attach;
    }
  });
});
