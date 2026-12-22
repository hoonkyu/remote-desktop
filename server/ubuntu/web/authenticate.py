import os
import pwd
import sys

import PAM

def verify(password):
    user = pwd.getpwuid(os.getuid()).pw_name
    prompted = False

    def conversation(_auth, messages, _data):
        nonlocal prompted
        responses = []
        for _, kind in messages:
            if kind == PAM.PAM_PROMPT_ECHO_OFF and not prompted:
                prompted = True
                responses.append((password, 0))
            elif kind in (PAM.PAM_TEXT_INFO, PAM.PAM_ERROR_MSG):
                responses.append(("", 0))
            else:
                return None
        return responses

    auth = PAM.pam()
    auth.start("rd-web", user, conversation)
    auth.authenticate()
    auth.acct_mgmt()
    return prompted and auth.get_item(PAM.PAM_USER) == user

if __name__ == "__main__":
    try:
        password = sys.stdin.buffer.read(513).decode()
        if (
            password
            and len(password.encode()) <= 512
            and "\0" not in password
            and verify(password)
        ):
            sys.exit(0)
    except PAM.error:
        pass
    sys.exit(1)
