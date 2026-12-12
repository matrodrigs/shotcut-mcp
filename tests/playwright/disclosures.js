async page => {
  await page.reload();
  const example = page.locator("#tools details").first();
  await example.scrollIntoViewIfNeeded();
  await page.evaluate(() => document.fonts.ready);
  for (const reducedMotion of ["no-preference", "reduce"]) {
    await page.emulateMedia({ reducedMotion });
    for (const open of [true, false]) {
      const heights = await example.evaluate(async details => {
        const samples = [details.offsetHeight];
        details.querySelector("summary").click();
        const end = performance.now() + 450;
        do {
          await new Promise(requestAnimationFrame);
          samples.push(details.offsetHeight);
        } while (performance.now() < end);
        return samples;
      });
      const start = heights[0];
      const finish = heights.at(-1);
      const animated = heights.some(h => h > Math.min(start, finish) && h < Math.max(start, finish));
      if ((open ? finish <= start : finish >= start) || animated !== (reducedMotion === "no-preference")) {
        throw new Error(`${open ? "Open" : "Close"} (${reducedMotion}): ${heights}`);
      }
    }
  }

  await page.setViewportSize({ width: 1920, height: 1080 });
  for (const expanded of [false, true]) {
    if (expanded) await page.locator("#faq summary").first().click();
    const [title, list] = await page.locator("#faq > *").evaluateAll(elements =>
      elements.map(element => element.getBoundingClientRect().toJSON())
    );
    const offset = title.top + title.height / 2 - list.top - list.height / 2;
    if (title.height >= list.height || Math.abs(offset) > 1) {
      throw new Error(`FAQ heading is not centered (expanded: ${expanded})`);
    }
  }
}
