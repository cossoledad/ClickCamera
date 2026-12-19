"""One socket-activated PAM check. Run as radxa, never as root."""
import os
import pwd
import sys

import PAM


def verify(password):
    user = pwd.getpwuid(os.getuid()).pw_name
    if user != "radxa" or not password or len(password) > 512 or b"\0" in password:
        return False

    def respond(auth, prompts, data):
        responses = []
        for _, kind in prompts:
            if kind == PAM.PAM_PROMPT_ECHO_OFF:
                responses.append((password.decode("utf8"), 0))
            elif kind == PAM.PAM_PROMPT_ECHO_ON:
                responses.append((user, 0))
            elif kind in (PAM.PAM_ERROR_MSG, PAM.PAM_TEXT_INFO):
                responses.append(("", 0))
            else:
                return None
        return responses

    pam = PAM.pam()
    pam.start("clickcamera")
    pam.set_item(PAM.PAM_USER, user)
    pam.set_item(PAM.PAM_CONV, respond)
    try:
        pam.authenticate(PAM.PAM_DISALLOW_NULL_AUTHTOK)
        pam.acct_mgmt()
        return pam.get_item(PAM.PAM_USER) == user
    except PAM.error:
        return False


if __name__ == "__main__":
    sys.stdout.buffer.write(b"1" if verify(sys.stdin.buffer.read(513)) else b"0")
