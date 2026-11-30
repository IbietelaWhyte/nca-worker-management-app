/**
 * The help page's questions and answers.
 *
 * Kept here, React-free like lib/rota.js and lib/dashboard.js, so the copy can be reviewed and
 * corrected without reading JSX — the people most likely to edit this file are the ones who
 * answer these questions for real, not the ones building the page.
 *
 * The copy is written for volunteers, not for staff: it names what you tap and what happens
 * next, and it never says "assignment" where "duty" will do.
 *
 * `audience: 'everyone'` shows to every signed-in user. `'heads'` sections are appended for
 * admins, HODs and assistant HODs — they get both halves rather than a separate page, because a
 * head of department also serves on rotas and gets the same texts as everybody else.
 */

export const FAQ_SECTIONS = [
    {
        id: 'everyone',
        title: 'For everyone',
        audience: 'everyone',
        items: [
            {
                question: 'How do I tell the app when I cannot serve?',
                answer: 'Open Availability and tap the dates you cannot serve. Tap a marked date again to undo it. You only mark the exceptions — every date you leave alone already counts as one you are free for, so there is nothing to do in a month you can serve throughout.',
            },
            {
                question: 'I got a text saying I have been scheduled.',
                answer: 'It is telling you, not asking you. One text lists every date you are on, and you will get reminders closer to the time — how many is up to your head of department. There is nothing to reply to — the app does not read replies.',
            },
            {
                question: 'I am on the rota but I cannot make it.',
                answer: 'Tell your head of department. They can take you off that date or put somebody else in your place, and you will get a text confirming it. They are the only ones who can, and nothing happens automatically, so the earlier you say, the easier it is to find cover. If it is a whole stretch of time rather than one date, ask them to book it as leave.',
            },
            {
                question: 'Why can I no longer change a date?',
                answer: 'Availability closes once a date is too close for anyone to act on the answer, and dates already past are always closed. The message on screen tells you the earliest date you can still change. If something has come up on a date you can no longer edit, tell your head of department directly.',
            },
            {
                question: 'How does the app decide who serves?',
                answer: 'It leaves out anyone who has marked themselves unavailable and anyone already serving elsewhere that same day, then works down from whoever served least recently. A quiet month usually means you were unavailable, already booked, or the team is bigger than the number of places.',
            },
            {
                question: 'Why was I signed out?',
                answer: "For safety, the app signs you out after 30 minutes with nothing happening, so somebody else at a shared computer cannot see people's contact details. A minute before, it asks whether you are still there; tap Stay signed in to carry on. Using the app in another tab counts too. Just sign in again — nothing you saved is lost.",
            },
            {
                question: 'How do I change my phone number or my password?',
                answer: 'Both are on the Account page. Keep your phone number up to date — your duties, your reminders and your availability link are all sent to it by text. A password needs at least 10 characters, with a lowercase letter, an uppercase letter, a number and a symbol. Forgotten it? Use Forgot password on the sign-in page and a reset link is emailed to you.',
            },
            {
                question: 'Does the app know whether I turned up?',
                answer: 'It can. Whoever runs the service can mark who arrived and then finish attendance, and anyone not marked is recorded as absent for that service. Nobody is texted or emailed about it — it is only there so your head of department can see how a rota actually went. If a date is recorded wrongly, tell your head and they can correct it.',
            },
            {
                question: 'What happens if I am on leave but still on the rota?',
                answer: 'You are excused rather than marked absent. Leave never takes you off a rota by itself, so your head is told about the clash and moves the duty — but if it is still there on the day, whoever takes attendance sees you were away and it is not counted against you.',
            },
        ],
    },
    {
        id: 'team',
        title: 'Setting up your team',
        audience: 'heads',
        items: [
            {
                question: 'What is the difference between a subteam and a role?',
                answer: 'A subteam is a group that serves together, like Team A and Team B, and can have its own number of workers per service. A role is the job somebody does on the day, like Head Usher. A worker can have both, or neither.',
            },
            {
                question: 'Can I make sure every rota has a Teacher?',
                answer: "Yes, per subteam. Edit the subteam and set how many of each role every rota needs, for example at least 1 Teacher and 2 Helpers. Those are picked first, taking turns among the people who hold that role, and any places left go to whoever is next whatever their role. If nobody with a required role is free on a date, that place is left empty and the date is marked short with the role named, so you can sort it out — it is never quietly given to somebody else. Each person's role comes from the Members tab. This only shapes rotas you generate from now on; it does not change ones already made.",
            },
            {
                question: 'Where do I set how many workers are scheduled per service?',
                answer: 'On the department. A subteam can override it with its own number, and a whole-department schedule fills each subteam to its own figure rather than sharing one total between them.',
            },
            {
                question: 'Can I add my whole team at once?',
                answer: 'Yes. Open the department and choose to import a CSV. Download the sample file, fill it in and upload it — you get a row-by-row preview before anything is saved. One bad row stops the whole import, and people already on your roster are flagged as duplicates rather than errors, so re-uploading a roster is safe. You can also fill in the optional role and subteam columns to place each new worker straight away — the names must match ones the department already has, and the import dialog lists them.',
            },
            {
                question: 'Can I name who is in charge each month, like a Teacher of the Month?',
                answer: 'Yes, once an administrator gives your department a monthly lead title, such as "Teacher of the Month". A tab with that name appears on the department: pick a month and name up to three people. They are shown at the top of that month\'s schedules and on the rota image you share. Because they serve every service that month, they are left out when that month\'s rotas are generated for your department, though they can still be scheduled in other departments. Name them before you generate the month: schedules already generated are not changed, so remove them from those yourself. You can name people months ahead.',
            },
            {
                question: 'Somebody needs to sign in to the app.',
                answer: 'Ask an administrator to create their account; only administrators can. They get an email invite and choose their own password, so nobody else ever knows it. The link lasts 24 hours — if it runs out, the administrator can resend it from the Workers page. A worker does not need an account to be scheduled — their duties, reminders and availability links reach them by text either way.',
            },
        ],
    },
    {
        id: 'rota',
        title: 'Building the rota',
        audience: 'heads',
        items: [
            {
                question: 'What do the three scopes mean when I create a schedule?',
                answer: 'Subteam schedules one group. Department only schedules the members who are not in any subteam. Whole department schedules everybody, filling each subteam to its own number of workers.',
            },
            {
                question: 'Can I plan a whole month in one go?',
                answer: 'Yes. Generating a month shows you every date first, with the workers it would pick and who is spare, and you can swap anybody before saving. Then choose Save Draft to keep working on it without telling anybody, or Finalize to publish it and text everyone on it.',
            },
            {
                question: 'What is a draft?',
                answer: 'A month you have saved but not published. Nobody on it is texted and workers cannot see it, so you can change it as much as you like. Drafts are under the Drafts tab on the Schedules page, grouped by month, and any head of the department can open and finish them. When it is right, finalize one rota or the whole month: everyone on it then gets one text listing their dates, within about 10 minutes. Delete month there removes the drafts without telling anybody.',
            },
            {
                question: 'Why was a date skipped or left understaffed?',
                answer: 'Either too few people were left once unavailability and same-day clashes were taken out, or a schedule already exists for that department and date. The preview gives the reason beside each date.',
            },
            {
                question: 'Some Sundays are bigger than others. Does the rota know?',
                answer: 'Yes, if an administrator has set them up under Special services — a monthly pattern such as the first Sunday, or a named one-off date. Workers take turns on those separately from ordinary Sundays, so the same few people do not end up on every big service. It does not change who is eligible: a special date is staffed from exactly the same team.',
            },
            {
                question: 'Can I change a rota after it has been generated?',
                answer: 'Yes. Open the schedule and use Swap to put somebody else in a duty, Remove to take somebody off, or Add worker to put another person on. Everybody affected gets a text, including the person coming off, unless the rota is still a draft, when nobody hears anything until you finalize it. There can only be one schedule per department, date and subteam, so adjust the existing one rather than generating a second.',
            },
        ],
    },
    {
        id: 'messages',
        title: 'Keeping workers informed',
        audience: 'heads',
        items: [
            {
                question: 'When do workers actually get a text?',
                answer: 'Once soon after the schedule is finalized (a draft texts nobody), listing every date they are on, and then once for each reminder you set on the schedule — a week out, three days out, the night before, whichever you choose. Reminders go out at the time you pick when you generate the schedule (any hour from 7am to 9pm, in the timezone you choose; 8am church time unless you change it), and a worker with several duties due that day gets one text covering all of them. You can also set no reminders at all if your team works off the printed rota.',
            },
            {
                question: 'The app let me schedule somebody who is unavailable.',
                answer: 'On purpose. When you add or swap somebody onto a date they marked off, are on leave for, or are already serving elsewhere on, you get a note saying so and the change still goes through — you have usually already spoken to them, and the app is in no position to overrule that. The same goes for taking somebody off and leaving the rota short: you are told, not blocked.',
            },
            {
                question: 'Somebody is away for a while. What do I do?',
                answer: 'Open Workers, find them and choose Leave, then set the first and last day they are away. If you do not know when they will be back, tick No end date yet, and set their last day from the same place once you do. While away they are not put on any rota and are not texted for availability, and they keep their departments and roles so nothing needs re-adding when they return. If they are already booked for dates inside that period you will see those listed before you confirm — those stay on the rota, and they will still get the reminder for them, so reassign them yourself. Use this rather than deactivating, which removes them from their departments altogether.',
            },
            {
                question: 'How do I collect availability from my team?',
                answer: 'Open the department and send an availability request. The text asks people for the dates they cannot serve, and says that no reply means they are free — so silence is a usable answer rather than a gap you have to chase. You can send it now or have it go out each month on a day you choose. Workers get a link that works without signing in, so it reaches the ones with no account too. Each message costs money to send, so it is never sent automatically on your behalf.',
            },
            {
                question: 'A worker shows "Replied STOP" or "Texts failing". What does that mean?',
                answer: 'The app has stopped texting them, because their phone company refused our messages for good: either they replied STOP to one of our texts, or the number cannot receive texts at all. They are still on their rotas, but they are not being told about them, so let them know another way. If they replied STOP, ask them to text START to the number our messages come from, then open Workers, choose Edit and save their phone to resume. If the number is wrong, correct it there.',
            },
            {
                question: 'How do I share the rota with people who do not use the app?',
                answer: 'Open the schedule and export the month as an image, then send it on however your team already talks. It is laid out to stay readable in a group chat.',
            },
        ],
    },
    {
        id: 'attendance',
        title: 'Attendance',
        audience: 'heads',
        items: [
            {
                question: 'How do I record who turned up?',
                answer: 'Open the service and tap Take Attendance — it appears from the service date onward, not before. Tap Mark here beside everyone who came, then tap Finish Attendance once. Anyone you have not tapped is recorded absent at that moment.',
            },
            {
                question: 'What if I forget to take attendance?',
                answer: 'Nothing is recorded and nobody is marked absent. A service only produces absences if somebody closes its attendance, so forgetting can never count against your team. The attendance report shows how many services were actually checked, so a thin month reads as thin rather than as perfect attendance.',
            },
            {
                question: 'Somebody arrived after I finished attendance. Can I fix it?',
                answer: 'Yes. Tap Reopen Attendance, mark them here, and finish again — or just mark them here, which clears the absence on its own. Reopening only undoes the absences; anyone already marked present stays marked.',
            },
            {
                question: 'Does anyone get told they were marked absent?',
                answer: 'No. No text and no email is sent, ever. The record exists so you can see a pattern and have the conversation yourself.',
            },
            {
                question: 'Where do I see who keeps missing their turns?',
                answer: 'Attendance in the sidebar. Pick a department and a period, and it lists everyone with what they were recorded for. Somebody who has missed several turns, or half of the few they were checked on, is flagged. Export CSV opens it in a spreadsheet.',
            },
        ],
    },
]

/**
 * The sections a given user should see.
 *
 * @param {boolean} isDepartmentHead True for admins, HODs and assistant HODs.
 * @returns {typeof FAQ_SECTIONS} Everyone's questions, followed by the management ones when they apply.
 */
export function faqSectionsFor(isDepartmentHead) {
    return FAQ_SECTIONS.filter(section => section.audience === 'everyone' || isDepartmentHead)
}
