def get_user(user_id):
    return fetch_user(user_id, include_org=True)
