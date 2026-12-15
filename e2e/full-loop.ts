/**
 * End-to-end: two users through the whole product in headless Chrome (docs/TESTING.md).
 *   sign up -> onboarding -> Home -> wish -> questions -> options -> lock -> evidence -> invite buddy
 *   -> buddy signs back in with a password -> accepts -> reviews -> points final -> feed -> move 2 opens
 * Needs: supabase start, the API serving the built app with ENV=test LLM_FAKE=1 (npm run e2e:serve).
 * Usage: npx tsx e2e/full-loop.ts [--shots=dir]   (BASE_URL defaults to http://localhost:8000)
 * It follows the live policy values (GET /api/v1/config), so serving with owners' original choices, e.g.
 *   BUDDY_DISCOVERY=search SURVEY_SCREENS=on MOVE_TAGS_SOURCE=user npm run e2e:serve
 * checks those paths too: buddy search as you type, the survey, tag choices, and "Add to profile".
 */
import { chromium, type Page } from "playwright-core";

const base = process.env.BASE_URL ?? "http://localhost:8000";
const shots = process.argv.find((a) => a.startsWith("--shots="))?.slice(8);
const id = Math.random().toString(36).slice(2, 7);
const errors: string[] = [];
const pages: Page[] = [];
let policy: Record<string, unknown> = {};

async function shot(p: Page, name: string) {
  if (shots) await p.screenshot({ path: `${shots}/${name}.png`, fullPage: true });
}

async function newPage(browser: import("playwright-core").Browser) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const p = await ctx.newPage();
  pages.push(p);
  p.on("pageerror", (e) => errors.push(String(e)));
  p.on("response", (r) => { if (r.status() >= 500) errors.push(`${r.status()} ${r.url()}`); });
  return p;
}

/** career: a listed career id, or { other } to type one that isn't listed (D-55). */
async function onboard(p: Page, name: string, handle: string, career: string | { other: string } = "data_analyst") {
  if (policy.ONBOARDING_REQUIRED === false) await p.getByRole("link", { name: "Finish profile" }).click();  // D-01: Home reminds
  await p.getByText("Where are you now?").waitFor();
  await p.getByLabel("Name", { exact: true }).waitFor();  // the form appears once the saved profile has loaded
  await p.getByLabel("Name", { exact: true }).fill(name);
  await p.getByLabel("Username").fill(handle);
  await p.getByLabel("Headline").fill("CS senior building data tools");
  await shot(p, `onboarding-${handle.split("_")[0]}`);
  await p.getByRole("button", { name: "Next" }).click();
  await p.getByLabel("Major").fill(typeof career === "string" ? "Computer Science" : "Nuclear Engineering");
  if (typeof career === "string") {
    await p.locator("select").selectOption(career);
  } else {
    await p.locator("select").selectOption("__other");
    await p.getByLabel("Your target career").fill(career.other);
  }
  await p.getByRole("button", { name: "Next" }).click();
  const skills = p.getByLabel("Search skills", { exact: true });
  for (const s of typeof career === "string" ? ["SQL", "Python"] : ["MATLAB", "Radiation safety"]) { await skills.fill(s); await skills.press("Enter"); }
  await p.getByPlaceholder("statistics").fill("statistics");
  await p.getByPlaceholder("statistics").press("Enter");
  await p.getByRole("button", { name: "Next" }).click();
  await p.getByRole("button", { name: "Next" }).click();
  await p.getByRole("button", { name: "Finish and go to Home" }).click();
  await p.getByRole("heading", { name: "Notifications" }).waitFor();
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH ?? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", headless: true });
  try {
    policy = (await (await fetch(`${base}/api/v1/config`)).json()).policies ?? {};
    console.log(`policies: BUDDY_DISCOVERY=${policy.BUDDY_DISCOVERY} SURVEY_SCREENS=${policy.SURVEY_SCREENS} MOVE_TAGS_SOURCE=${policy.MOVE_TAGS_SOURCE} CONTRIBUTION_FROM_EVIDENCE=${policy.CONTRIBUTION_FROM_EVIDENCE} WISH_CHAT=${policy.WISH_CHAT}`);
    // ---- User A: password sign-up and onboarding (Module 1)
    const a = await newPage(browser);
    await a.goto(`${base}/`);
    await a.getByRole("heading", { name: "Impact++", level: 1 }).waitFor();
    await shot(a, "landing");
    await a.getByRole("link", { name: "Get started" }).click();
    await a.getByRole("heading", { name: "Create your account" }).waitFor();
    await a.getByLabel("Email").fill(`sam-${id}@example.com`);
    await a.getByLabel("Password").fill("test-password-123");
    await a.getByRole("button", { name: "Create account" }).click();
    await onboard(a, "Sam Rivera", `sam_${id}`);
    await shot(a, "home-empty");

    // ---- Wish -> questions -> options -> lock (Module 2)
    await a.getByRole("link", { name: "Start a wish" }).first().click();
    await a.getByRole("heading", { name: "What do you want to make happen?" }).waitFor();
    await a.getByLabel("Your wish").fill("Get a data analyst internship for next summer");
    await a.getByRole("button", { name: "Continue" }).click();
    await a.getByRole("heading", { name: "A bit of context" }).waitFor();
    await a.getByLabel("Why do you want this?").fill("I want real experience before I graduate");
    const chat = policy.WISH_CHAT !== "off";
    if (chat) {                                       // D-57: the guide answers in scope, and refuses the rest
      await a.getByLabel("Ask the guide a question").fill("Why do you ask why I want this?");
      await a.getByRole("button", { name: "Ask", exact: true }).click();
      await a.getByText("start with the smallest part").waitFor();
      await a.getByLabel("Ask the guide a question").fill("Write my cover letter for me (off-topic)");
      await a.getByRole("button", { name: "Ask", exact: true }).click();
      await a.getByText("I can only help with your wish, your moves and your evidence").waitFor();
      await shot(a, "chat");
    }
    await a.getByRole("button", { name: "Continue" }).click();
    // Pilot fixes: Back to change an answer, "None of these", and a typed answer.
    await a.getByText("Question 1 of 3").waitFor();
    await a.locator("main button.min-h-14").nth(1).click();
    await a.getByText("Question 2 of 3").waitFor();
    await a.getByRole("button", { name: "Back", exact: true }).click();
    await a.getByText("Question 1 of 3").waitFor();
    await a.getByRole("button", { name: "None of these", exact: true }).click();
    await a.getByText("Question 2 of 3").waitFor();
    await a.getByRole("button", { name: "Type my own answer" }).click();
    await a.getByLabel("Your answer").fill("About ten hours a week");
    await a.getByRole("button", { name: "Next", exact: true }).click();
    await a.getByText("Question 3 of 3").waitFor();
    if (chat) await a.getByText("You answered question 2").waitFor();
    await a.locator("main button.min-h-14").nth(0).click();
    await a.getByRole("heading", { name: "Pick your first move" }).waitFor();
    await a.locator("button[aria-pressed]").filter({ hasText: "Fake move" }).first().waitFor();
    await shot(a, "options");
    await a.getByText("Done when:").first().waitFor();
    await a.getByRole("button", { name: "None of these fit" }).click();
    await a.getByRole("button", { name: "Too big" }).click();
    await a.getByRole("button", { name: "Show different options" }).click();
    await a.locator("button[aria-pressed]").filter({ hasText: "Fake move" }).nth(1).click();
    await a.getByRole("button", { name: "Lock in move 1" }).click();
    await a.getByRole("button", { name: "I've done this, add evidence" }).waitFor();
    await a.getByText("In progress").first().waitFor();
    const wishUrl = a.url();
    if (policy.SURVEY_SCREENS === "on") {             // D-46: the Wish Engine survey, quick-mode rating only
      await a.getByRole("heading", { name: "How useful is this move for your wish?" }).waitFor();
      await a.getByRole("button", { name: "4", exact: true }).click();
      await shot(a, "survey");
      await a.getByRole("button", { name: "Submit", exact: true }).click();
      await a.getByRole("heading", { name: "How useful is this move for your wish?" }).waitFor({ state: "detached" });
    }

    // ---- Evidence -> rubric -> pending points (Module 3). D-56: write-up, two files and a link in one submission,
    // saved as a draft that survives a reload; then a new version that keeps the files.
    await a.getByRole("button", { name: "I've done this, add evidence" }).click();
    await a.getByRole("heading", { name: "Add your evidence" }).waitFor();
    await a.getByLabel("Write-up").fill("What I did: queried a city open-data table with three SQL queries. What came of it: a chart in a README.");
    if (policy.CHAT_FREE_TEXT !== false) {            // D-57: the check points out gaps, never writes
      await a.getByRole("button", { name: "Check my write-up" }).click();
      await a.getByText("Not covered yet").waitFor();
    }
    await a.getByLabel("Choose files").setInputFiles([
      { name: "queries.txt", mimeType: "text/plain", buffer: Buffer.from("SELECT ward, count(*) FROM permits GROUP BY ward;\n") },
      { name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("Permits per ward, 2025. Ward 3 is highest.\n") },
    ]);
    await a.getByText("notes.txt").waitFor();
    await a.getByText("queries.txt").waitFor();
    const linkSaved = a.waitForResponse((r) => r.request().method() === "PUT" && r.url().includes("/evidence-drafts")
      && (r.request().postData() ?? "").includes("permits-readme") && r.ok());
    await a.getByLabel("Link 1").fill("https://example.com/permits-readme");
    await linkSaved;                                 // the autosave landed
    await a.getByText("Draft saved").waitFor();
    await a.reload();
    await a.getByRole("heading", { name: "Add your evidence" }).waitFor();
    await a.getByText("queries.txt").waitFor();
    if (!(await a.getByLabel("Write-up").inputValue()).includes("three SQL queries")) throw new Error("draft write-up was not restored");
    if (policy.MOVE_TAGS_SOURCE === "user") {         // D-11 user: Growth-Validation's tag choices
      await a.getByLabel("Activity type").selectOption("explore");
      await a.getByLabel("Difficulty").selectOption("easy");
    }
    await shot(a, "evidence-form");
    await a.getByRole("button", { name: "Submit evidence" }).click();
    await a.getByText("pending").first().waitFor({ timeout: 20_000 });
    await a.getByRole("button", { name: "Open queries.txt" }).waitFor();
    await shot(a, "evidence-pending");

    await a.getByRole("button", { name: "Edit and resubmit" }).click();
    await a.getByRole("heading", { name: "Edit and resubmit" }).waitFor();
    await a.getByText("Keep notes.txt").waitFor();
    await a.getByLabel("Write-up").fill("What I did: queried a city open-data table with three SQL queries and checked them against the city's totals. What came of it: a chart in a README. Next: add a second year.");
    await a.getByRole("button", { name: "Submit new version" }).click();
    await a.getByRole("heading", { name: "Replace your evidence?" }).waitFor();
    await a.getByRole("button", { name: "Replace it" }).click();
    await a.getByText("Replaced", { exact: true }).waitFor({ timeout: 20_000 });
    await a.getByText("pending").first().waitFor({ timeout: 20_000 });
    await shot(a, "evidence-new-version");

    // ---- User B signs up, then A invites B as reviewer (Module 4)
    const b = await newPage(browser);
    await b.goto(`${base}/auth/sign-up`);
    await b.getByRole("heading", { name: "Create your account" }).waitFor();
    await b.getByLabel("Email").fill(`priya-${id}@example.com`);
    await b.getByLabel("Password").fill("test-password-123");
    await b.getByRole("button", { name: "Create account" }).click();
    await onboard(b, "Priya K", `priya_${id}`, { other: "Nuclear engineer" });
    await b.getByRole("button", { name: "Open profile menu" }).click();
    await b.getByRole("button", { name: "Sign out" }).click();

    if (policy.BUDDY_DISCOVERY === "search") {       // D-35 search: mike-branch's search as you type
      await a.getByLabel("Find a buddy by handle, or invite by email").fill(`iya_${id}`);
      await a.getByRole("button", { name: `Invite @priya_${id}` }).waitFor();
      await shot(a, "buddy-search");
      await a.getByRole("button", { name: `Invite @priya_${id}` }).click();
    } else {
      await a.getByLabel("Invite by handle or email").fill(`priya_${id}`);
      await a.getByRole("button", { name: "Send invite" }).click();
    }
    await a.getByText("invited").waitFor();

    // B signs back in with a password
    await b.getByRole("heading", { name: "Sign in" }).waitFor();
    await b.getByLabel("Email").fill(`priya-${id}@example.com`);
    await b.getByLabel("Password").fill("test-password-123");
    await b.getByRole("button", { name: "Sign in", exact: true }).click();
    await b.getByRole("heading", { name: "Notifications" }).waitFor({ timeout: 20_000 });
    await b.getByText(/invited you as a reviewer/).first().waitFor();
    await shot(b, "buddy-home");
    await b.goto(`${base}/buddies`);
    await b.getByRole("heading", { name: "Buddies" }).waitFor();
    await b.getByRole("button", { name: /Invitations/ }).click();
    await b.getByRole("button", { name: "Accept" }).click();
    await b.getByRole("button", { name: /To review/ }).click();
    await b.getByRole("link", { name: "Review", exact: true }).click();
    await b.getByRole("button", { name: "4", exact: true }).click();
    await b.getByRole("button", { name: "Yes, I confirm it" }).click();
    await b.getByLabel("Comment (optional)").fill("Ran the queries, they work. Nice chart.");
    await shot(b, "review");
    await b.getByRole("button", { name: "Send feedback" }).click();
    await b.getByRole("heading", { name: "Buddies" }).waitFor();

    // ---- A: points final, notifications, next move open (Modules 3 and 5)
    await a.goto(wishUrl);
    await a.getByText("Validated").first().waitFor();
    await a.getByRole("heading", { name: "Pick your second move" }).waitFor();
    await shot(a, "wish-validated-next");
    if (policy.CONTRIBUTION_FROM_EVIDENCE === "suggest") {  // D-45: the offer on validated evidence
      await a.getByRole("button", { name: "Add to profile" }).click();
      await a.getByText("Added to your profile as a verified contribution.").waitFor();
    }
    await a.goto(`${base}/`);
    for (const t of ["Points validated", "left feedback", "Next move ready", "Move locked"]) await a.getByText(t).first().waitFor();
    await shot(a, "home-feed");
    await a.goto(`${base}/growth`);
    await a.getByText("Impact Score").waitFor();
    await shot(a, "growth");

    if (errors.length) throw new Error(`browser errors:\n${errors.join("\n")}`);
    console.log("e2e OK");
  } catch (e) {
    console.error("e2e FAILED:", e, errors.join("\n"));
    for (const [i, p] of pages.entries()) {
      console.error(`page ${i}: ${p.url()}`);
      if (shots) await p.screenshot({ path: `${shots}/FAIL-${i}.png`, fullPage: true }).catch(() => {});
    }
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
})();
