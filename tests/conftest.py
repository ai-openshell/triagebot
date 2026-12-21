# SPDX-FileCopyrightText: Copyright (c) 2025-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
import pytest

from triagebot import audit


@pytest.fixture(autouse=True)
def _reset_audit_bot_id():
    """Keep the audit module's bot ID from leaking between tests."""
    audit.set_bot_id("")
    yield
    audit.set_bot_id("")
