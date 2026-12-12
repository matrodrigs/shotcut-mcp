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
}
