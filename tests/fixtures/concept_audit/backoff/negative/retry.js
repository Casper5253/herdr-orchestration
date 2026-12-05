async function send(payload) {
  for (let attempt = 0; attempt < 5; attempt++) {
    try {
      return await post(payload);
    } catch (error) {
      const delay = 1000 * Math.random();
      await new Promise((resolve) => setTimeout(resolve, delay));
    }
  }
}
