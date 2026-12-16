const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const source = fs.readFileSync("script.js", "utf8");
const extract = name => {
  const match = source.match(new RegExp("^function " + name + "\\([\\s\\S]*?^}\\r?$", "m"));
  assert.ok(match, `Expected function ${name} in script.js`);
  return match[0];
};

test("buildDeliverableReviewContext formats notes and deduplicated email refs", () => {
  const ctx = {};
  vm.runInNewContext(extract("buildDeliverableReviewContext"), ctx);
  const text = ctx.buildDeliverableReviewContext({
    notes: "Check Panel LP AIC rating.",
    noteItems: [
      {
        text: "Confirm lighting fixture type F1 mounting.",
        emailRefs: [
          { subject: "RFI 12", sender: "GC <gc@example.com>", excerpt: "Need voltage confirmation." },
        ],
      },
    ],
    emailRefs: [
      { subject: "RFI 12", sender: "GC <gc@example.com>", excerpt: "Need voltage confirmation." },
      { subject: "Bulletin 2", sender: "Arch <a@example.com>", excerpt: "Updated ceiling plan." },
    ],
  });
  assert.match(text, /Check Panel LP AIC rating/);
  assert.match(text, /Confirm lighting fixture type F1 mounting/);
  assert.equal(text.match(/Email: RFI 12/g).length, 1);
  assert.match(text, /Email: Bulletin 2/);
});

test("formatReviewProgressText and updateReviewBadge handle running, ready, and cancelled states", () => {
  const ctx = {
    submittalReviews: [
      { project: "100", deliverable: "d1", status: "cancelled" },
      { project: "100", deliverable: "d2", status: "ready" },
    ],
  };
  vm.runInNewContext(
    [
      extract("reviewKey"),
      extract("formatReviewProgressText"),
      extract("updateReviewBadge"),
    ].join("\n"),
    ctx
  );
  assert.equal(
    ctx.formatReviewProgressText({
      progress: { lastAction: "Reading E01.00.pdf p.2", filesRead: [1, 2], totalFiles: 4, pagesRead: 5 },
    }),
    "Reading E01.00.pdf p.2 (2/4 files · 5 pages)"
  );
  const cancelledBtn = { dataset: { reviewKey: ctx.reviewKey("100", "d1") }, style: {} };
  ctx.updateReviewBadge(cancelledBtn);
  assert.equal(cancelledBtn.hidden, true);
  const readyBtn = { dataset: { reviewKey: ctx.reviewKey("100", "d2") }, style: {} };
  ctx.updateReviewBadge(readyBtn);
  assert.equal(readyBtn.hidden, false);
  assert.equal(readyBtn.textContent, "Review ready");
});

test("chooseTemplateReferences and showSubmittalReviews parse cleanly as standalone extracted blocks", () => {
  const templateFn = extract("chooseTemplateReferences");
  const reviewBlock = source.slice(
    source.indexOf("let submittalReviews ="),
    source.indexOf("function createDeliverableActionsDropdown(")
  );
  assert.doesNotThrow(() => new vm.Script(templateFn));
  assert.doesNotThrow(() => new vm.Script(reviewBlock));
  assert.match(templateFn, /start_word_review/);
  assert.match(templateFn, /Previous issue PDF/);
  assert.match(templateFn, /Discipline scope/);
  assert.match(templateFn, /Save to Word \(\.docx\)/);
  assert.match(reviewBlock, /suggest_submittal_files/);
  assert.match(reviewBlock, /Submittal review preset/);
  assert.match(reviewBlock, /cancel_submittal_review/);
  assert.match(reviewBlock, /Re-run with tweaks/);
});
