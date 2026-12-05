test('chromium only', () => {
  test.skip(project !== 'chromium', 'not chromium');
  expect(1).toBe(1);
});
