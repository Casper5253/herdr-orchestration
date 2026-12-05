def find(a):
    if not a:
        return 0
    for item in a:
        if item > 2:
            return item
    return 0
