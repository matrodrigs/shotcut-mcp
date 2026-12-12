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
}
