async page => {
  const browser = page.context().browser();
  const mobile = await browser.newPage({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: browser.browserType().name() !== "firefox",
    reducedMotion: "no-preference",
  });
  try {
    await mobile.goto(page.url());
    const next = mobile.getByRole("button", { name: "Next shot" });
    const color = () => next.evaluate(button => getComputedStyle(button).color);
    const resting = await color();
    await next.tap();
    await next.evaluate(button => Promise.all(button.getAnimations().map(animation => animation.finished)));
    if (await color() !== resting) throw new Error("Button stayed highlighted after a tap");

    await mobile.getByRole("button", { name: "Mute audio" }).tap();
    await mobile.getByRole("button", { name: "Play timeline" }).tap();
    await mobile.getByRole("button", { name: "Pause timeline" }).waitFor();
    await next.tap();
    const fading = await mobile.locator(".film .showing").evaluate(image => image.getAnimations().length);
    if (!fading) throw new Error("Skipping a shot during playback lost the transition");
  } finally {
    await mobile.close();
  }
}
