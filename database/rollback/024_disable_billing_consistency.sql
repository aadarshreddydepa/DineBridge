-- Emergency switch, for use only if a false positive of the commit-time checks blocks service:
-- bills cannot be issued or paid although the figures are right. It disables the deferred
-- consistency triggers and nothing else: the guards that keep issued bills from being edited stay.
-- While they are off, run `SELECT * FROM billing_integrity_report()` daily and re-enable them
-- with the same statements and ENABLE in place of DISABLE as soon as the cause is fixed.
BEGIN;
ALTER TABLE bill DISABLE TRIGGER bill_consistent;
ALTER TABLE bill_line DISABLE TRIGGER bill_line_consistent;
ALTER TABLE bill_tax_group DISABLE TRIGGER bill_tax_group_consistent;
ALTER TABLE bill_adjustment DISABLE TRIGGER bill_adjustment_consistent;
ALTER TABLE payment DISABLE TRIGGER payment_consistent;
ALTER TABLE credit_note DISABLE TRIGGER credit_note_consistent;
ALTER TABLE tip DISABLE TRIGGER tip_shared;
ALTER TABLE tip_share DISABLE TRIGGER tip_share_shared;
ALTER TABLE dining_visit DISABLE TRIGGER dining_visit_billing;
COMMIT;
