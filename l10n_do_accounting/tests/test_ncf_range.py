from datetime import date, timedelta

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, tagged

from .common import L10nDOTestsCommon


@tagged("post_install", "-at_install")
class TestNcfRange(L10nDOTestsCommon):
    """NCF ranges with series B (the company is not an e-CF issuer); e-CF is covered by the Miramar connector."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Range = cls.env["l10n_do.ncf.range"]
        cls.company = cls.do_company
        cls.b01 = cls.do_document_type["fiscal"]
        cls.b04 = cls.do_document_type["credit_note"]
        cls.journal = cls.fiscal_sale_journal
        cls.today = fields.Date.context_today(cls.env.user)
        cls.next_year = cls.today + timedelta(days=365)

    def _range(self, start, end, document_type=None, **values):
        return self.Range.create(dict({
            "company_id": self.company.id, "document_type_id": (document_type or self.b01).id,
            "number_from": start, "number_to": end, "date_expiration": self.next_year,
        }, **values))

    def _enable(self):
        self.company.l10n_do_ncf_range_enabled = True

    def _draft(self, invoice_date=None, number=None):
        values = {
            "move_type": "out_invoice", "partner_id": self.fiscal_partner.id, "journal_id": self.journal.id,
            "invoice_date": invoice_date or self.today, "l10n_latam_document_type_id": self.b01.id,
            "invoice_line_ids": [(0, 0, {"product_id": self.product_itbis_18.id, "quantity": 1, "price_unit": 100})],
        }
        if number:
            values["l10n_latam_document_number"] = number
        return self.env["account.move"].create(values)

    def _post(self, invoice_date=None, number=None):
        move = self._draft(invoice_date, number)
        move.action_post()
        return move

    def _numbers(self, moves):
        return [m.l10n_do_fiscal_number for m in moves]

    # ------------------------------------------------------------------ numbering
    def test_without_the_setting_numbering_is_unchanged(self):
        self._range(50, 60)
        moves = self._post(number="B0100000001") | self._post()
        self.assertEqual(self._numbers(moves), ["B0100000001", "B0100000002"])
        self.assertFalse(moves.l10n_do_ncf_range_id)

    def test_first_invoice_takes_the_start_of_the_range_without_typing_it(self):
        record = self._range(1, 100)
        self._enable()
        draft = self._draft()
        self.assertFalse(draft.l10n_do_enable_first_sequence, "the number is not typed by hand")
        draft.action_post()
        self.assertEqual((draft.l10n_do_fiscal_number, draft.l10n_do_ncf_range_id), ("B0100000001", record))
        self.assertEqual(draft.l10n_do_ncf_expiration_date, self.next_year)

    def test_gap_between_ranges_jumps_to_the_next_one(self):
        self._range(1, 2)
        later = self._range(101, 200)
        self._enable()
        moves = self._post() | self._post() | self._post()
        self.assertEqual(self._numbers(moves), ["B0100000001", "B0100000002", "B0100000101"])
        self.assertEqual(moves[2].l10n_do_ncf_range_id, later)

    def test_next_number_starts_mid_range(self):
        """A company coming from another system at 3,471 of its 1 - 3,652 range."""
        record = self._range(1, 3652, date_start=date(2026, 4, 23), date_expiration=date(2027, 12, 31))
        self.assertEqual((record.number_next, record.alert_number), (1, 3286))
        record.number_next = 3471
        record.invalidate_recordset()  # what the form reads back after saving
        self.assertEqual((record.number_start, record.number_next, record.remaining), (3471, 3471, 182))
        self._enable()
        move = self._post(invoice_date=max(self.today, date(2026, 4, 23)))
        self.assertEqual(move.l10n_do_fiscal_number, "B0100003471")
        record.invalidate_recordset()
        self.assertEqual((record.number_next, record.last_used, record.state), (3472, 3471, "in_use"))
        with self.assertRaisesRegex(ValidationError, "ya se emitió hasta el 3471"), self.env.cr.savepoint():
            record.number_next = 3000
        with self.assertRaisesRegex(ValidationError, "entre 1 y 3652"), self.env.cr.savepoint():
            record.number_next = 4000

    def test_inactive_line_waits_until_it_is_activated(self):
        self._range(1, 1)
        following = self._range(2, 10, active=False)
        self._enable()
        self._post()
        draft = self._draft()
        self.assertTrue(draft.l10n_do_ncf_range_blocked)
        self.assertIn("Se agotaron los rangos de B01", draft.l10n_do_ncf_range_message)
        following.active = True
        draft.invalidate_recordset()
        draft.action_post()
        self.assertEqual((draft.l10n_do_fiscal_number, draft.l10n_do_ncf_range_id), ("B0100000002", following))

    def test_exhausted_and_expired_do_not_confirm(self):
        self._range(1, 1)
        self._range(2, 10, date_expiration=self.today - timedelta(days=1))
        self._enable()
        self._post()
        with self.assertRaisesRegex(UserError, "venció"), self.env.cr.savepoint():
            self._post()

    def test_credit_note_uses_the_b04_range_without_expiration(self):
        self._range(1, 100)
        b04 = self._range(30, 50, document_type=self.b04, date_expiration=False)
        self._enable()
        invoice = self._post()
        refund = self.env["account.move"].create({
            "move_type": "out_refund", "partner_id": self.fiscal_partner.id, "journal_id": self.journal.id,
            "invoice_date": self.today, "l10n_latam_document_type_id": self.b04.id,
            "l10n_do_origin_ncf": invoice.l10n_do_fiscal_number,
            "invoice_line_ids": [(0, 0, {"product_id": self.product_itbis_18.id, "quantity": 1, "price_unit": 100})],
        })
        refund.action_post()
        self.assertEqual((refund.l10n_do_fiscal_number, refund.l10n_do_ncf_range_id), ("B0400000030", b04))

    def test_missing_expiration_does_not_confirm(self):
        self._range(1, 100, date_expiration=False)
        self._enable()
        with self.assertRaisesRegex(UserError, "no tiene fecha de vencimiento"), self.env.cr.savepoint():
            self._post()

    # ------------------------------------------------------------------ records and screens
    def test_series_b_has_eight_digits(self):
        record = self._range(1, 10)
        self.assertEqual((record.encf_from, record.encf_to), ("B0100000001", "B0100000010"))
        with self.assertRaisesRegex(ValidationError, "8 dígitos"), self.env.cr.savepoint():
            self._range(1, 10 ** 8)

    def test_checks(self):
        self._range(1, 100)
        with self.assertRaisesRegex(ValidationError, "se cruza"), self.env.cr.savepoint():
            self._range(50, 150)
        self._range(50, 150, active=False)  # an inactive line may repeat numbers
        with self.assertRaisesRegex(ValidationError, "termina antes"), self.env.cr.savepoint():
            self._range(300, 200)
        with self.assertRaisesRegex(ValidationError, "NCF de alerta"), self.env.cr.savepoint():
            self._range(400, 500, alert_number=10)
        self.assertEqual(self._range(1001, 1100).alert_number, 1090, "10 % before the end by default")

    def test_ranges_are_added_from_the_document_type(self):
        self._range(1, 10, active=False)
        self.assertEqual(len(self.b01.l10n_do_ncf_range_ids), 1, "the type lists inactive lines too")
        with Form(self.b01) as form:
            with form.l10n_do_ncf_range_ids.new() as line:
                line.number_from = 11
                line.number_to = 500
                line.date_expiration = self.next_year
        added = self.b01.l10n_do_ncf_range_ids.filtered(lambda r: r.number_from == 11)
        self.assertEqual((added.company_id, added.alert_number, added.active), (self.company, 451, True))
        self.assertEqual(self.b01.doc_code_prefix, "B01", "the type itself is not changed")

    def test_journal_shows_the_ranges_of_its_types(self):
        record = self._range(1, 10)
        self.assertIn(record, self.journal.l10n_do_ncf_range_ids)
        action = self.journal.action_l10n_do_open_ncf_ranges()
        self.assertEqual(action["res_model"], "l10n_do.ncf.range")

    def test_settings_show_the_setting(self):
        settings = self.env["res.config.settings"].create({})
        self.assertFalse(settings.l10n_do_ncf_range_enabled)
        self.assertEqual(settings.l10n_do_ncf_range_expiry_days, 30)

    # ------------------------------------------------------------------ activation
    def test_activation_requires_a_range_for_the_types_in_use(self):
        self._post(number="B0100000001")
        with self.assertRaisesRegex(ValidationError, "no tiene ningún rango activo de B01"), self.env.cr.savepoint():
            self._enable()
        self._range(2, 100)
        self._enable()
        self.assertEqual(self._post().l10n_do_fiscal_number, "B0100000002")

    def test_activation_only_checks_the_family_in_use(self):
        """A company that moved to e-CF still has old B01 invoices: no B01 range is asked for."""
        self._post(number="B0100000001")
        self.company.l10n_do_ecf_issuer = True
        self._enable()
        self.assertTrue(self.company.l10n_do_ncf_range_enabled)

    def test_cron_warns_when_nothing_follows(self):
        record = self._range(1, 3, alert_number=2)
        self.company.l10n_do_ncf_range_user_id = self.env.user
        self._enable()
        self._post()
        self._post()
        self.Range._cron_l10n_do_ncf_range_alerts()
        self.Range._cron_l10n_do_ncf_range_alerts()
        self.assertEqual(len(record.activity_ids.filtered(lambda a: "por agotarse" in (a.summary or ""))), 1)
        record.activity_ids.unlink()
        self._range(4, 10)
        self.Range._cron_l10n_do_ncf_range_alerts()
        self.assertFalse(record.activity_ids, "nothing to warn about when the next range is active")
