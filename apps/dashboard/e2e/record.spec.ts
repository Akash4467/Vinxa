import { expect, type Page, test } from "@playwright/test";

// Acceptance scenarios 1-6 and 9-10 (docs/PROJECT_PLAN.md): record with real speech recognition,
// survive a page reload, stop, and get the final transcript and notes. The fake microphone plays the
// "ask not what your country can do for you" speech in a loop; the live pass may split it.

const PHRASE = /what your country can do for you/i;

async function meetingIdOf(page: Page): Promise<string> {
  await expect(page).toHaveURL(/\?id=/);
  return new URL(page.url()).searchParams.get("id") as string;
}

test("record, reload, stop and read the final meeting", async ({ page, request }) => {
  await page.goto("/record/");
  await page.getByLabel("Title").fill("Playwright acceptance");
  await page.getByRole("button", { name: "Start recording" }).click();
  const id = await meetingIdOf(page);

  try {
    // 1-3: segments appear without a refresh.
    await expect(page.getByRole("status").filter({ hasText: "Connection: connected" })).toBeVisible();
    await expect(page.locator(".indicator")).toContainText("Recording");
    const transcript = page.getByRole("list", { name: "Transcript" });
    await expect(transcript).toContainText(PHRASE, { timeout: 90_000 });

    // 4: every line shown live is a row in PostgreSQL; finished ones match it word for word.
    const shown = await transcript.getByRole("listitem").evaluateAll((items) =>
      items.map((li) => ({ id: li.id.replace("segment-", ""), final: li.classList.contains("final"), text: li.querySelector(".segment-text")?.textContent })),
    );
    const stored = new Map<string, { status: string; asr_text: string; normalized_text: string | null }>(
      (await (await request.get(`/api/meetings/${id}/transcript`)).json()).segments.map((s: { id: string }) => [s.id, s]),
    );
    for (const line of shown) {
      const row = stored.get(line.id);
      expect(row, `segment ${line.id} is not stored`).toBeTruthy();
      if (line.final) expect(row?.normalized_text ?? row?.asr_text).toBe(line.text);
    }

    // 5-6: a reload keeps the transcript and the recording open; recording resumes in this window.
    const before = await transcript.getByRole("listitem").count();
    await page.reload();
    await expect(page.getByRole("list", { name: "Transcript" })).toContainText(PHRASE);
    expect(await page.getByRole("list", { name: "Transcript" }).getByRole("listitem").count()).toBeGreaterThanOrEqual(before);
    await page.getByRole("button", { name: "Resume recording" }).click();
    await expect(page.locator(".indicator")).toContainText("Recording");
    await page.waitForTimeout(3000);

    // 9-10: stop; the worker replaces the live transcript with the final one, then writes notes.
    await page.getByRole("button", { name: "Stop" }).click();
    await page.getByRole("link", { name: "Open meeting" }).click();
    await expect(page.getByText("Final", { exact: true })).toBeVisible({ timeout: 180_000 });
    await expect(page.getByRole("list", { name: "Transcript" })).toContainText(PHRASE);
    await expect(page.getByRole("heading", { name: "Action items" })).toBeVisible({ timeout: 180_000 });

    const final = await request.get(`/api/meetings/${id}/transcript`);
    expect((await final.json()).source).toBe("final");
  } finally {
    await request.post(`/api/meetings/${id}/stop`); // a recording must be stopped before deletion
    expect((await request.delete(`/api/meetings/${id}`)).status()).toBe(204);
  }
});
