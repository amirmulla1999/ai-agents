// Automated accessibility check (axe-core) for rendered components: names, labels, roles, ARIA, headings,
// landmarks, lists, duplicate ids. jsdom has no layout, so colour contrast is measured separately
// (the theme's contrast tests) and is switched off here.
import axe from "axe-core";
import { expect } from "vitest";

// axe measures icon fonts on a canvas, which jsdom does not implement; without one it simply skips that check.
HTMLCanvasElement.prototype.getContext = (() => null) as typeof HTMLCanvasElement.prototype.getContext;

export async function expectAccessible(container: Element, { page = true }: { page?: boolean } = {}) {
  const result = await axe.run(container, {
    rules: {
      "color-contrast": { enabled: false },
      // A component on its own has no <main>; a page rendered inside the app shell does.
      region: { enabled: page },
    },
    resultTypes: ["violations"],
  });
  const problems = result.violations.map(
    (v) => `${v.id} (${v.impact}): ${v.help}\n${v.nodes.map((n) => `    ${n.target.join(" ")} — ${n.failureSummary?.split("\n")[1]?.trim() ?? ""}`).join("\n")}`,
  );
  expect(problems, problems.join("\n")).toEqual([]);
}
