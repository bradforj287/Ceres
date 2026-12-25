"""Flag evaluation stub + digest job."""

FLAGS = {"JK-2001": True, "JK-2002": True, "JK-2003": True,
         "JK-2004": False, "JK-2005": True}


def flag_enabled(flag_id):
    return FLAGS.get(flag_id, False)


def send_weekly_digest(users):
    # JK-2005 email_digest_weekly: rollout complete September.
    if flag_enabled("JK-2005"):
        return [f"digest->{u}" for u in users]
    return []
