"""`manage.py check_billing_integrity`: sound books pass, anything else exits non-zero and says what."""
import logging

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction

from tests import billing
from tests.factory import set_ctx


def test_sound_books_pass(alpha, capsys):
    billing.enable_billing(alpha)
    order, bill_id = billing.billed_visit(alpha)
    billing.pay(alpha, bill_id)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    call_command("check_billing_integrity")
    assert "1 bill(s) checked, no problems" in capsys.readouterr().out


def test_a_bill_whose_content_does_not_match_its_hash_fails_the_check(alpha, caplog, capsys):
    billing.enable_billing(alpha)
    bill_id = billing.raw_bill(alpha, billing.served_visit(alpha)["visit_id"])   # written by SQL: its hash is not real
    caplog.set_level(logging.CRITICAL)
    with pytest.raises(CommandError) as caught:
        call_command("check_billing_integrity")
    assert "1 billing integrity problem(s) found" in str(caught.value)
    assert f"bill {bill_id}: content hash does not match the stored rows" in caplog.text
    assert "content hash does not match" in capsys.readouterr().err


def test_a_broken_figure_is_reported_by_check_name_and_the_log_carries_no_amount(alpha, caplog, capsys):
    billing.enable_billing(alpha)
    order, bill_id = billing.billed_visit(alpha)
    caplog.set_level(logging.CRITICAL)
    with transaction.atomic():
        billing.raw_payment(alpha, bill_id, billing.BASE["total_paise"] + 1)   # more than the bill: C9
        with pytest.raises(CommandError):
            call_command("check_billing_integrity")
        transaction.set_rollback(True)   # or the commit-time check would fail this test when it ends
    assert f"check C9 failed for bill {bill_id}" in caplog.text
    assert "62801" not in caplog.text and "62801" in capsys.readouterr().err   # figures go to the terminal only
