"""The 1Password prompts name every setting and prerequisite the person meets on the way.

On a first Windows run the owner was unsure whether to turn on the SSH agent at the sign-in
step, was surprised by 1Password asking whether OpenSSH was disabled, and could not turn on
Windows Hello in 1Password because Windows had none set up.
"""

from __future__ import annotations

import start_base as base


def test_the_sign_in_prompt_says_the_ssh_agent_comes_next() -> None:
    assert "SSH agent" in base.MESSAGES["sign-in.prompt"]
    assert "next step" in base.MESSAGES["sign-in.prompt"]


def test_the_agent_step_says_1password_will_ask_about_the_service() -> None:
    reason = base.MESSAGES["agent.reason"]
    assert "1Password" in reason and "asks" in reason and "disabled" in reason


def test_the_windows_integrations_prompt_says_how_to_set_up_windows_hello() -> None:
    prompt = base.MESSAGES["integrations.prompt-windows"]
    assert "Unlock using Windows Hello" in prompt
    assert "PIN" in prompt
    assert "Sign-in options" in prompt
