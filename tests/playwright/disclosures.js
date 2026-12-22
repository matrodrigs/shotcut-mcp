async page => {
  await page.reload();
  const downloads = await page.locator("a[download]").evaluateAll(links =>
    links.map(link => [link.closest("section")?.id, link.pathname])
  );
  if (downloads.length !== 1 || downloads[0][0] !== "tools" || !downloads[0][1].endsWith("/assets/parallax.zip")) {
    throw new Error("Offer the teaser download only next to the prompts");
  }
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

  const questions = page.locator("#faq summary");
  const layout = () => page.locator("#faq > *").evaluateAll(elements =>
    elements.map(element => element.getBoundingClientRect().toJSON())
  );
  for (const width of [1920, 901, 390]) {
    await page.setViewportSize({ width, height: 1080 });
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    const heading = await page.locator("#workflow h2").boundingBox();
    const guide = await page.locator("#workflow .inline").boundingBox();
    const demo = await page.locator("#workflow [data-demo]").boundingBox();
    if (width === 390) {
      if (demo.y < guide.y + guide.height || Math.abs(demo.x + (demo.width - width) / 2) > 1) {
        throw new Error("Demo is not centered below the steps");
      }
    } else {
      const above = demo.y - (heading.y + heading.height);
      const below = guide.y - (demo.y + demo.height);
      if (Math.abs(above - below) > 1) throw new Error(`Uneven demo spacing at ${width}px`);
    }
    const [title, list] = await layout();
    const top = title.top - list.top;
    if (width === 390) {
      if (title.bottom > list.top) throw new Error("FAQ heading overlaps the questions");
    } else if (top <= 0 || Math.abs(top + (title.height - list.height) / 2) > 1) {
      throw new Error(`FAQ heading is not centered at ${width}px`);
    }
    for (const index of [0, 2, 0, 2]) {
      await questions.nth(index).click();
      const [heading, answers] = await layout();
      if (Math.abs(heading.top - answers.top - top) > 1) {
        throw new Error(`FAQ heading moved at ${width}px`);
      }
    }
  }
}
