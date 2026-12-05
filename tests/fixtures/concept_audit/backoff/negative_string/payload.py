def run(retry):
    payload = "time.sleep(1)"
    for attempt in range(retry):
        print(payload, attempt)
