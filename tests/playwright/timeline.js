async page => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.reload();
  const seek = page.getByRole("slider", { name: "Scrub through First Light" });
  const box = await seek.boundingBox();
  const clock = page.locator("#now");
  const preview = page.locator(".skimmer");
  const initial = await clock.textContent();
  for (const [frame, scene, time] of [
    [0, "launch", "00:00:00:00"],
    [96, "eagle", "00:00:04:00"],
    [168, "visor", "00:00:07:00"],
    [288, "footprint", "00:00:12:00"],
    [479, "earthrise", "00:00:19:23"],
  ]) {
    const x = box.x + 1 + frame / 479 * (box.width - 2);
    await page.mouse.move(x, box.y + box.height / 2);
    if (!await preview.isVisible()) throw new Error("Missing timeline preview");
    const image = await preview.locator("img").getAttribute("src");
    if (!image.endsWith(scene + ".webp") || !(await preview.textContent()).includes(time)) {
      throw new Error(`Wrong frame at ${time}`);
    }
    if (await clock.textContent() !== initial) throw new Error("Hover changed playback");
  }
  await page.mouse.move(0, 0);
  if (await preview.isVisible()) throw new Error("Preview stayed open");
  await page.emulateMedia({ reducedMotion: "no-preference" });
  const film = page.locator(".film");
  const center = box.y + box.height / 2;
  const start = box.x + box.width * .1;
  await page.mouse.move(start, center);
  await page.mouse.down();
  await page.mouse.move(start + 3, center);
  const fading = await film.locator(".showing").evaluate(image => image.getAnimations().length);
  await page.mouse.move(box.x + box.width * .5, center, { steps: 8 });
  await page.mouse.up();
  if (!fading) throw new Error("Slight movement canceled the shot transition");
  if (await film.evaluate(el => el.getAnimations({ subtree: true }).length)) {
    throw new Error("A transition continued during scrubbing");
  }
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.getByRole("button", { name: "Next shot" }).click();
  if (await clock.textContent() !== "00:00:12:00") throw new Error("Wrong cut");
  const moving = await page.locator(".screen").evaluate(el => el.getAnimations({ subtree: true }).length);
  if (moving) throw new Error("Motion enabled with reduced motion");
}
