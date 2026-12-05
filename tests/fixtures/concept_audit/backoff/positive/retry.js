async function send(payload) {
  for (let attempt = 0; attempt < 5; attempt++) {
    try {
      return await post(payload);
    } catch (error) {
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  }
}
