from unittest.mock import MagicMock, patch

import pytest
from twilio.base.exceptions import TwilioRestException

import app.service.sms.service as sms_module
from app.core.exceptions import TooManyRequestsError
from app.repository.workers.repository import WorkerRepository
from app.service.sms.service import SendResult, SMSService

PROMPT_URL = "https://app.example.com/availability/abc"

# A character outside this alphabet silently switches the whole message to UCS-2, which cuts a
# segment from 160 characters to 70 and so doubles or triples the cost of a long message.
GSM7 = set(
    "@£$¥èéùìòÇØøÅå_ÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
    "\n\r\f^{}\\[~]|€"
)


@pytest.fixture
def service():
    # The Twilio client reaches out on construction; nothing here sends, so stub it out.
    with patch("app.service.sms.service.TwilioClient"):
        yield SMSService(worker_repo=MagicMock(spec=WorkerRepository))


def notice_body(service, duties) -> str:
    """Send a notice and return the body that reached send_sms."""
    with patch.object(SMSService, "send_sms", return_value=True) as send:
        service.send_assignment_notice(
            to="+14165550101",
            worker_name="Ada",
            duties=duties,
        )
    return str(send.call_args.args[1])


class TestAssignmentNoticeBody:
    """The exact strings, because these go to real phones and nothing downstream inspects them."""

    def test_a_single_date_names_its_department(self, service):
        body = notice_body(service, [("Ushering", "Sun 02 Aug at 09:00")])
        assert body == "Hi Ada, you have been scheduled for Sun 02 Aug at 09:00 in Ushering."

    def test_several_dates_in_one_department_name_it_once(self, service):
        body = notice_body(
            service,
            [("Ushering", "Sun 02 Aug at 09:00"), ("Ushering", "Sun 09 Aug at 09:00")],
        )
        assert "you have been scheduled for 2 dates - Ushering: Sun 02 Aug at 09:00, Sun 09 Aug at 09:00." in body
        assert body.count("Ushering") == 1

    def test_several_departments_are_grouped_separately(self, service):
        body = notice_body(
            service,
            [
                ("Ushering", "Sun 02 Aug at 09:00"),
                ("Choir", "Sun 09 Aug at 09:00"),
                ("Ushering", "Sun 16 Aug at 09:00"),
            ],
        )
        assert (
            "you have been scheduled for 3 dates - "
            "Ushering: Sun 02 Aug at 09:00, Sun 16 Aug at 09:00; Choir: Sun 09 Aug at 09:00." in body
        )

    def test_an_unnameable_department_falls_back_to_dates_only(self, service):
        # Rather than a dangling ": ". The notice still has to go out.
        body = notice_body(service, [("", "Sun 02 Aug at 09:00"), ("Choir", "Sun 09 Aug at 09:00")])
        assert "you have been scheduled for 2 dates: Sun 02 Aug at 09:00, Sun 09 Aug at 09:00." in body
        assert "Choir" not in body

    def test_a_lone_unnameable_department_still_reads_as_a_sentence(self, service):
        body = notice_body(service, [("", "Sun 02 Aug at 09:00")])
        assert body == "Hi Ada, you have been scheduled for Sun 02 Aug at 09:00."

    @pytest.mark.parametrize(
        "duties",
        [
            [("Ushering", "Sun 02 Aug at 09:00")],
            [("Ushering", "Sun 02 Aug at 09:00"), ("Choir", "Sun 09 Aug at 09:00")],
            [("", "Sun 02 Aug at 09:00")],
        ],
    )
    def test_the_body_stays_inside_gsm_7(self, service, duties):
        # A character outside GSM-7 (an em dash, a curly quote) silently switches the whole message
        # to UCS-2, which cuts a segment from 160 characters to 70 and doubles the cost of a long
        # roster. The separator between groups is a plain hyphen for exactly this reason.
        body = notice_body(service, duties)
        assert not (set(body) - GSM7), f"non-GSM-7 characters: {sorted(set(body) - GSM7)}"


def reminder_body(service, duties=None) -> str:
    """Send a pre-service reminder and return the body that reached send_sms."""
    with patch.object(SMSService, "send_sms", return_value=True) as send:
        service.send_reminder(
            to="+14165550101",
            worker_name="Ada",
            duties=duties if duties is not None else [("Ushering", "Sun 02 Aug at 09:00")],
        )
    return str(send.call_args.args[1])


class TestReminderBody:
    """Untested until the confirmation link came out of it, which is how the tail survived so long."""

    def test_it_is_a_statement_with_nothing_to_answer(self, service):
        # No link and no "reply CONFIRM": there is no Twilio inbound webhook, so anything that
        # invited a reply would invite one nobody reads.
        assert reminder_body(service) == (
            "Hi Ada, a reminder that you are scheduled for Sun 02 Aug at 09:00 in Ushering."
        )

    def test_several_due_dates_arrive_as_one_sentence(self, service):
        # A ladder of lead times across a month of Sundays is what makes this a list rather than
        # a single date: the sweep groups a person's due duties, so the body has to carry them.
        body = reminder_body(
            service,
            [("Ushering", "Sun 02 Aug at 09:00"), ("Ushering", "Sun 09 Aug at 09:00")],
        )
        assert body == (
            "Hi Ada, a reminder that you are scheduled for "
            "2 dates - Ushering: Sun 02 Aug at 09:00, Sun 09 Aug at 09:00."
        )

    def test_an_unnameable_department_still_reads_as_a_sentence(self, service):
        assert reminder_body(service, [("", "Sun 02 Aug at 09:00")]) == (
            "Hi Ada, a reminder that you are scheduled for Sun 02 Aug at 09:00."
        )

    @pytest.mark.parametrize(
        "duties",
        [
            [("Ushering", "Sun 02 Aug at 09:00")],
            [("Ushering", "Sun 02 Aug at 09:00"), ("Choir", "Sun 09 Aug at 09:00")],
            [("", "Sun 02 Aug at 09:00")],
        ],
    )
    def test_the_body_stays_inside_gsm_7(self, service, duties):
        body = reminder_body(service, duties)
        assert not (set(body) - GSM7), f"non-GSM-7 characters: {sorted(set(body) - GSM7)}"


class TestDutyLabel:
    """The subteam rides in the label, so _describe_duties groups by department and subteam together."""

    def test_adds_the_subteam_in_brackets(self):
        assert SMSService.duty_label("Children's Church", "Nursery") == "Children's Church (Nursery)"

    def test_leaves_a_department_without_a_subteam_alone(self):
        assert SMSService.duty_label("Ushering", None) == "Ushering"

    def test_a_blank_department_stays_blank_whatever_the_subteam(self):
        # _describe_duties reads "" as "could not name the department" and drops the framing.
        # " (Nursery)" would defeat that and print a dangling label.
        assert SMSService.duty_label("", "Nursery") == ""


class TestSubteamInBodies:
    """Whole bodies, because the wording is the feature: which room, not just which team."""

    def test_one_reminder_names_the_subteam(self, service):
        label = SMSService.duty_label("Children's Church", "Nursery")
        assert reminder_body(service, [(label, "Sun 02 Aug at 09:00")]) == (
            "Hi Ada, a reminder that you are scheduled for Sun 02 Aug at 09:00 in Children's Church (Nursery)."
        )

    def test_dates_group_by_department_and_subteam(self, service):
        nursery = SMSService.duty_label("Children's Church", "Nursery")
        toddlers = SMSService.duty_label("Children's Church", "Toddlers")
        choir = SMSService.duty_label("Choir", None)
        body = notice_body(
            service,
            [
                (nursery, "Sun 02 Aug at 09:00"),
                (nursery, "Sun 09 Aug at 09:00"),
                (toddlers, "Sun 16 Aug at 09:00"),
                (choir, "Sun 23 Aug at 11:00"),
            ],
        )
        assert body == (
            "Hi Ada, you have been scheduled for 4 dates - "
            "Children's Church (Nursery): Sun 02 Aug at 09:00, Sun 09 Aug at 09:00; "
            "Children's Church (Toddlers): Sun 16 Aug at 09:00; "
            "Choir: Sun 23 Aug at 11:00."
        )
        assert not (set(body) - GSM7), f"non-GSM-7 characters: {sorted(set(body) - GSM7)}"


def cancellation_body(service, department_name="Ushering") -> str:
    """Cancel a single duty and return the body that reached send_sms.

    One duty through send_duties_cancelled is what a single removal sends. These expected strings
    are the ones the old one-date method produced, so they also prove merging the two changed no
    wording.
    """
    with patch.object(SMSService, "send_sms", return_value=True) as send:
        service.send_duties_cancelled(
            to="+14165550101", worker_name="Ada", duties=[(department_name, "Sun 02 Aug at 09:00")]
        )
    return str(send.call_args.args[1])


class TestSingleCancellationBody:
    """The message with no retry behind it — worth asserting whole more than any other."""

    def test_it_says_there_is_nothing_to_do(self, service):
        # The first thing a volunteer wonders is whether they owe a reply. There is no inbound
        # webhook, so anything question-shaped would go unread.
        assert cancellation_body(service) == (
            "Hi Ada, you are no longer scheduled for Sun 02 Aug at 09:00 in Ushering. No action needed."
        )

    def test_an_unnameable_department_drops_the_framing(self, service):
        # Rather than a dangling " in ". The same rule _describe_duties follows.
        assert cancellation_body(service, department_name="") == (
            "Hi Ada, you are no longer scheduled for Sun 02 Aug at 09:00. No action needed."
        )

    def test_the_body_stays_inside_gsm_7(self, service):
        body = cancellation_body(service)
        assert not (set(body) - GSM7), f"non-GSM-7 characters: {sorted(set(body) - GSM7)}"


def duties_cancelled_body(service, duties) -> str:
    """Send a month's cancellation and return the body that reached send_sms."""
    with patch.object(SMSService, "send_sms", return_value=True) as send:
        service.send_duties_cancelled(to="+14165550101", worker_name="Ada", duties=duties)
    return str(send.call_args.args[1])


class TestDutiesCancelledBody:
    """Deleting a month of finalized rotas: one text per person, no retry behind it."""

    def test_a_month_of_dates_in_one_message(self, service):
        body = duties_cancelled_body(
            service, [("Ushering", "Sun 01 Mar at 09:00"), ("Ushering", "Sun 08 Mar at 09:00")]
        )
        assert body == (
            "Hi Ada, you are no longer scheduled for 2 dates - Ushering: Sun 01 Mar at 09:00, Sun 08 Mar at 09:00."
            " No action needed."
        )

    def test_one_date_reads_like_the_single_cancellation(self, service):
        # The same sentence a head's single removal sends, so the two never drift apart.
        assert duties_cancelled_body(service, [("Ushering", "Sun 02 Aug at 09:00")]) == (
            "Hi Ada, you are no longer scheduled for Sun 02 Aug at 09:00 in Ushering. No action needed."
        )

    def test_the_body_stays_inside_gsm_7(self, service):
        body = duties_cancelled_body(service, [("Ushering", "Sun 01 Mar at 09:00"), ("", "Sun 08 Mar at 09:00")])
        assert not (set(body) - GSM7), f"non-GSM-7 characters: {sorted(set(body) - GSM7)}"


def prompt_body(service, worker_name="Ada", department_name="Ushering", url=PROMPT_URL) -> str:
    """Send an availability prompt and return the body that reached send_sms."""
    with patch.object(SMSService, "send_sms", return_value=True) as send:
        service.send_availability_prompt(
            to="+14165550101",
            worker_name=worker_name,
            department_name=department_name,
            availability_url=url,
        )
    return str(send.call_args.args[1])


class TestAvailabilityPromptBody:
    """The exact string, because this is the whole feature for anyone without a login account."""

    def test_it_asks_for_the_dates_they_cannot_serve(self, service):
        # Negative, and unambiguously so. The rota treats an unrecorded date as available, so a
        # message asking who is free collects an answer nothing acts on.
        assert prompt_body(service) == (
            f"Hi Ada, tell Ushering any dates you CANNOT serve. No reply means you are free: {PROMPT_URL}"
        )

    def test_it_says_what_doing_nothing_means(self, service):
        # Most people read the text and never tap through, so the one who ignores it has to
        # learn from the message itself that silence counts as "I am free".
        assert "No reply means you are free" in prompt_body(service)

    def test_the_body_stays_inside_gsm_7(self, service):
        body = prompt_body(service)
        assert not (set(body) - GSM7), f"non-GSM-7 characters: {sorted(set(body) - GSM7)}"

    def test_the_wording_stays_within_its_character_budget(self, service):
        # A second segment doubles the cost of prompting a whole department, every month. Name,
        # department and URL are all out of this code's hands — a 36-character token alone eats
        # half a segment — so what is guarded is the wording itself, which is the only part a
        # future edit can inflate. 70 is a little above today's 68: enough to reword, not enough
        # to add a sentence.
        body = prompt_body(service, worker_name="", department_name="", url="")
        assert len(body) <= 70, f"the fixed wording now costs {len(body)} characters: {body!r}"

    def test_a_typical_prompt_fits_one_segment(self, service):
        # The ordinary case: a first name, a short department, and a link on a real host.
        body = prompt_body(
            service,
            worker_name="Ada",
            department_name="Ushering",
            url="https://rota.example.ca/availability/" + "0" * 36,
        )
        assert len(body) <= 160, f"{len(body)} characters spills into a second segment: {body}"


class TestManualSendCooldown:
    """A head's "send now" can repeat only once per cooldown for the same rota or department."""

    @pytest.fixture(autouse=True)
    def _fresh(self):
        sms_module._manual_sends.clear()
        yield
        sms_module._manual_sends.clear()

    def test_the_first_send_goes_through_and_a_repeat_is_refused(self, service):
        service.claim_manual_send("schedule:a")
        with pytest.raises(TooManyRequestsError, match="again in 15 minutes"):
            service.claim_manual_send("schedule:a")

    def test_different_rotas_do_not_share_a_cooldown(self, service):
        service.claim_manual_send("schedule:a")
        service.claim_manual_send("schedule:b")  # no raise
        service.claim_manual_send("prompt:a")  # no raise

    def test_a_send_after_the_cooldown_goes_through(self, service):
        with patch("app.service.sms.service.time.monotonic", return_value=1_000.0):
            service.claim_manual_send("schedule:a")
        with patch("app.service.sms.service.time.monotonic", return_value=1_000.0 + 15 * 60):
            service.claim_manual_send("schedule:a")  # no raise

    def test_reports_the_minutes_left(self, service):
        with patch("app.service.sms.service.time.monotonic", return_value=1_000.0):
            service.claim_manual_send("schedule:a")
        with (
            patch("app.service.sms.service.time.monotonic", return_value=1_000.0 + 14 * 60 + 1),
            pytest.raises(TooManyRequestsError, match="again in 1 minute\\."),
        ):
            service.claim_manual_send("schedule:a")

    def test_a_cooldown_of_zero_turns_it_off(self, service, monkeypatch):
        monkeypatch.setattr(sms_module.settings, "manual_send_cooldown_minutes", 0)
        service.claim_manual_send("schedule:a")
        service.claim_manual_send("schedule:a")  # no raise


class TestSendOutcome:
    """A refusal about the recipient's number must stop every retry; anything else must not."""

    TO = "+14165550101"

    @staticmethod
    def refuse(service, code):
        service.client.messages.create.side_effect = TwilioRestException(400, "/Messages", "refused", code=code)

    def test_a_sent_message_is_truthy(self, service):
        result = service.send_sms(self.TO, "hi")

        assert result is SendResult.SENT
        assert result
        service.worker_repo.mark_sms_blocked.assert_not_called()

    @pytest.mark.parametrize("code", [21610, 21211, 21614])
    def test_a_permanent_refusal_blocks_the_number(self, service, code):
        self.refuse(service, code)

        result = service.send_sms(self.TO, "hi")

        assert result is SendResult.BLOCKED
        assert not result
        service.worker_repo.mark_sms_blocked.assert_called_once_with(self.TO, code)

    @pytest.mark.parametrize("code", [20429, 21408, 30001, None])
    def test_any_other_twilio_error_is_left_to_retry(self, service, code):
        self.refuse(service, code)

        assert service.send_sms(self.TO, "hi") is SendResult.FAILED
        service.worker_repo.mark_sms_blocked.assert_not_called()

    def test_a_network_error_is_left_to_retry(self, service):
        service.client.messages.create.side_effect = ConnectionError("reset")

        assert service.send_sms(self.TO, "hi") is SendResult.FAILED
        service.worker_repo.mark_sms_blocked.assert_not_called()

    def test_failing_to_record_the_block_still_reports_it(self, service):
        self.refuse(service, 21610)
        service.worker_repo.mark_sms_blocked.side_effect = RuntimeError("db down")

        assert service.send_sms(self.TO, "hi") is SendResult.BLOCKED
