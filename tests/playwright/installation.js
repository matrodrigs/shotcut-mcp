async page => {
  await page.reload();
  await page.evaluate(() => document.fonts.ready);
  for (const width of [1920, 1024, 390]) {
    await page.setViewportSize({ width, height: 900 });
    const [title, text] = await page.locator("#install .intro > *").evaluateAll(elements =>
      elements.map(element => element.getBoundingClientRect().toJSON())
    );
    if (width === 390) {
      if (text.top < title.bottom || text.left !== title.left) throw new Error("Installation text must stack on mobile");
    } else {
      const distance = text.top + text.height / 2 - title.top - title.height / 2;
      if (Math.abs(distance) > 1) throw new Error(`Installation text is off center by ${distance}px at ${width}px`);
    }
  }
  const tabs = page.getByRole("tab");
  const first = tabs.first();
  if (await first.getAttribute("id") !== "tab-codex" || await first.getAttribute("aria-selected") !== "true") {
    throw new Error("Codex must be the first and default installation tab");
  }
  await first.press("ArrowRight");
  if (await tabs.nth(1).getAttribute("id") !== "tab-claude" || !await page.locator("#setup-claude").isVisible()) {
    throw new Error("Claude Code must follow Codex in the installation tabs");
  }
  await tabs.nth(2).click();
  const download = page.getByRole("link", { name: "Download .mcpb" });
  if (!await download.isVisible() || !(await download.getAttribute("href")).endsWith(".mcpb")) {
    throw new Error("Claude Desktop must link directly to the extension");
  }
  await first.click();
  const setup = page.locator("#setup-codex");
  if (!await setup.isVisible()) throw new Error("Codex setup is hidden");
  if (await page.locator("#install details[open]").count()) throw new Error("Setup instructions start collapsed");
  await setup.getByText("Install the plugin", { exact: true }).click();
  await setup.locator("#codex-plugin-command").waitFor({ state: "visible" });
  await setup.getByText("Manual setup", { exact: true }).click();
  for (const platform of ["Windows", "macOS"]) {
    const section = setup.locator("details[name='platforms']").filter({ hasText: platform });
    await section.locator("summary").click();
    await section.locator("code").waitFor({ state: "visible" });
  }
  await page.locator(".verify summary").click();
  await page.locator(".verify a[href='#tools']").click();
  const prompt = page.locator("#tools details[open] blockquote");
  await prompt.waitFor({ state: "visible" });
  if (!(await prompt.textContent()).includes("Hello, Shotcut")) {
    throw new Error("The first edit must work without the teaser download");
  }
  await page.locator("#title-preview summary").click();
  await page.locator("#title-preview blockquote").waitFor({ state: "visible" });
  if (!(await prompt.textContent()).includes("result/teaser.mlt")) throw new Error("Missing teaser exercise");
  if (!await page.locator("#tools a[download]").isVisible()) {
    throw new Error("The teaser should be available next to the first prompt");
  }
}
