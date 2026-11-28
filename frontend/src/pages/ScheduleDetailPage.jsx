import { useParams, useNavigate } from 'react-router-dom'
import { useScheduleDetail } from '@/hooks/useScheduleDetail'
import { useAuth } from '@/context/AuthContext'
import AssignmentsList from '@/components/schedules/AssignmentsList'
import WorkerPickerDialog from '@/components/schedules/WorkerPickerDialog'
import { describeLeadTime } from '@/components/schedules/ReminderLeadTimesField'
import { formatReminderHour } from '@/components/schedules/ReminderTimeFields'
import { Button } from '@/components/ui/button'
import { Alert } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { formatSlotRange, summarizeStaffing } from '@/lib/staffing'
import UnderstaffedBadge from '@/components/schedules/UnderstaffedBadge'
import MonthlyLeadsBanner from '@/components/schedules/MonthlyLeadsBanner'
import { useMonthlyLeads } from '@/hooks/useMonthlyLeads'
import { Label } from '@/components/ui/label'
import { ArrowLeft, Bell, ClipboardCheck, RotateCcw, Send, UserPlus } from 'lucide-react'
import { isHere, tally } from '@/lib/attendance'
import FinishAttendanceDialog from '@/components/schedules/FinishAttendanceDialog'
import FinalizeDialog from '@/components/schedules/FinalizeDialog'
import { format } from 'date-fns'
import { useState, useEffect, useMemo } from 'react'
import { getSubteamsByDepartment } from '@/api/subteams'
import { getAssignableWorkers } from '@/api/schedules'
import { getRolesByDepartment } from '@/api/roles'
import {
    Dialog,
    DialogContent,
    DialogDescription,
    DialogFooter,
    DialogHeader,
    DialogTitle,
} from '@/components/ui/dialog'

export default function ScheduleDetailPage() {
    const { id } = useParams()
    const navigate = useNavigate()
    const { isAdmin, isDepartmentHead } = useAuth()
    const {
        schedule,
        loading,
        error,
        changeAssignmentRole,
        addWorker,
        swapWorker,
        removeWorker,
        markHere,
        undoHere,
        finishAttendance,
        reopenAttendance,
        sendRemindersForSchedule,
        finalize,
    } = useScheduleDetail(id)
    // scheduled_date is "2026-11-17", so its month key is the first seven characters plus "-01".
    const monthlyLeads = useMonthlyLeads(
        schedule?.department_id,
        schedule ? `${schedule.scheduled_date.slice(0, 7)}-01` : null
    )
    const [reminderLoading, setReminderLoading] = useState(false)
    const [reminderMessage, setReminderMessage] = useState(null)
    const [finalizeOpen, setFinalizeOpen] = useState(false)
    const [finalizeBusy, setFinalizeBusy] = useState(false)
    const [finalizeError, setFinalizeError] = useState(null)
    const [showEmptySubteams, setShowEmptySubteams] = useState(true)
    const [allSubteams, setAllSubteams] = useState([])
    const [subteamsLoading, setSubteamsLoading] = useState(false)
    const [departmentRoles, setDepartmentRoles] = useState([])
    // Who may still be added, each with the subteam they would land in. Fetched when the
    // picker opens rather than with the page: it changes with every edit, and nothing else
    // on screen needs it.
    const [candidates, setCandidates] = useState([])
    const [candidatesLoading, setCandidatesLoading] = useState(false)
    // null | { mode: 'add' } | { mode: 'swap', assignment } — one picker for the whole page.
    const [picker, setPicker] = useState(null)
    const [removeTarget, setRemoveTarget] = useState(null)
    // Attendance is a mode the page is in, not a per-row control — see the comment in
    // AssignmentsList. `attendanceBusyId` stops a double-fire on one row while its write is in
    // flight, which matters because the taps are optimistic.
    const [takingAttendance, setTakingAttendance] = useState(false)
    const [attendanceBusyId, setAttendanceBusyId] = useState(null)
    const [finishOpen, setFinishOpen] = useState(false)
    const [editBusy, setEditBusy] = useState(false)
    const [editError, setEditError] = useState(null)
    const [editWarnings, setEditWarnings] = useState([])

    // Fetch all subteams for the department
    useEffect(() => {
        const fetchSubteams = async () => {
            if (!schedule?.department_id) return
            setSubteamsLoading(true)
            try {
                const response = await getSubteamsByDepartment(schedule.department_id)
                setAllSubteams(response.data || [])
            } catch (err) {
                console.error('Failed to fetch subteams:', err)
                setAllSubteams([])
            } finally {
                setSubteamsLoading(false)
            }
        }
        fetchSubteams()
    }, [schedule?.department_id])

    // Fetch the department's roles for the per-assignment role selector
    useEffect(() => {
        const fetchRoles = async () => {
            if (!schedule?.department_id) return
            try {
                const response = await getRolesByDepartment(schedule.department_id)
                setDepartmentRoles(response.data || [])
            } catch (err) {
                console.error('Failed to fetch roles:', err)
                setDepartmentRoles([])
            }
        }
        fetchRoles()
    }, [schedule?.department_id])

    // Group and filter assignments by subteam
    const groupedAssignments = useMemo(() => {
        if (!schedule) return []

        const assignments = schedule?.schedule_assignments ?? []

        // Group assignments by subteam
        const grouped = {}

        // Group by subteam_id (null = unassigned)
        assignments.forEach(assignment => {
            const key = assignment.subteam_id || 'unassigned'
            if (!grouped[key]) {
                grouped[key] = {
                    subteamId: assignment.subteam_id,
                    subteamName: assignment.subteams?.name || 'Unassigned',
                    assignments: [],
                }
            }
            grouped[key].assignments.push(assignment)
        })

        // Add empty subteams if toggle is on
        if (showEmptySubteams) {
            allSubteams.forEach(subteam => {
                const key = subteam.id
                if (!grouped[key]) {
                    grouped[key] = {
                        subteamId: subteam.id,
                        subteamName: subteam.name,
                        assignments: [],
                    }
                }
            })
        }

        // Convert to array and sort
        const result = Object.values(grouped).sort((a, b) => {
            // Unassigned first
            if (a.subteamName === 'Unassigned') return -1
            if (b.subteamName === 'Unassigned') return 1
            // Then alphabetical
            return a.subteamName.localeCompare(b.subteamName)
        })

        return result
    }, [schedule, showEmptySubteams, allSubteams])

    const runEdit = async action => {
        setEditBusy(true)
        setEditError(null)
        try {
            setEditWarnings(await action())
            return true
        } catch (err) {
            setEditError(err.response?.data?.detail ?? 'That change could not be saved')
            return false
        } finally {
            setEditBusy(false)
        }
    }

    const handlePick = async workerId => {
        const done = await runEdit(() =>
            picker?.mode === 'swap'
                ? swapWorker(picker.assignment.id, workerId)
                : addWorker(workerId)
        )
        if (done) setPicker(null)
    }

    const handleRemove = async () => {
        const done = await runEdit(() => removeWorker(removeTarget.id))
        if (done) setRemoveTarget(null)
    }

    const openPicker = async next => {
        setEditError(null)
        setEditWarnings([])
        setPicker(next)
        // Always refetched: an add or a removal changes who is still eligible, and a stale
        // list would offer somebody who is already serving.
        setCandidatesLoading(true)
        try {
            const response = await getAssignableWorkers(id)
            setCandidates(response.data ?? [])
        } catch (err) {
            console.error('Failed to fetch assignable workers:', err)
            setCandidates([])
        } finally {
            setCandidatesLoading(false)
        }
    }

    const handleSendReminders = async schedule => {
        // Worth saying out loud, because it used to be false: a manual send once burned the
        // automatic reminder, and now records nothing, so the ladder still fires as planned.
        if (
            !confirm(
                'Text everyone on this rota now? Their scheduled reminders still go out as planned.'
            )
        )
            return
        setReminderLoading(true)
        setReminderMessage(null)
        try {
            const result = await sendRemindersForSchedule(schedule.id)
            setReminderMessage(result.message)
        } catch (err) {
            setReminderMessage(`Failed to send reminders: ${err.message}`)
        } finally {
            setReminderLoading(false)
        }
    }

    if (loading) {
        return (
            <div className="flex items-center justify-center h-64">
                <p className="text-muted-foreground">Loading schedule...</p>
            </div>
        )
    }

    if (error || !schedule) {
        return (
            <div className="space-y-4">
                <Button variant="outline" onClick={() => navigate('/schedules')}>
                    <ArrowLeft size={16} className="mr-2" /> Back
                </Button>
                <Alert variant="destructive">
                    <p className="text-sm">{error ?? 'Schedule not found'}</p>
                </Alert>
            </div>
        )
    }

    const assignments = schedule?.schedule_assignments ?? []
    const totalCount = assignments.length
    const staffing = summarizeStaffing(schedule)
    const reminderLadder = schedule.reminder_days_before ?? []
    const canManage = isAdmin || isDepartmentHead
    const counts = tally(assignments)
    const attendanceClosed = Boolean(schedule.attendance_closed_at)
    // Only from the service date onward. Marking somebody present for a rota three weeks out is
    // nonsense, and since most rotas on screen are future ones a permanently disabled button
    // would be clutter on the common case — so it is absent rather than disabled.
    const serviceHasHappened = schedule.scheduled_date <= format(new Date(), 'yyyy-MM-dd')
    const isDraft = schedule.is_draft
    const untapped = assignments.filter(a => !isHere(a))

    const handleMarkHere = async assignment => {
        setAttendanceBusyId(assignment.id)
        setEditError(null)
        try {
            setEditWarnings(
                isHere(assignment) ? await undoHere(assignment.id) : await markHere(assignment.id)
            )
        } catch (err) {
            setEditError(err.response?.data?.detail ?? 'That could not be recorded')
        } finally {
            setAttendanceBusyId(null)
        }
    }

    const handleFinish = async () => {
        if (await runEdit(finishAttendance)) {
            setFinishOpen(false)
            setTakingAttendance(false)
        }
    }

    const handleReopen = async () => {
        if (await runEdit(reopenAttendance)) setTakingAttendance(true)
    }

    return (
        <div className="space-y-6">
            {/* Header */}
            <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                <div className="flex min-w-0 items-center gap-4">
                    {/* Back to the tab it came from, in its department: a draft is reached from
                        Drafts, which is not the default view. */}
                    <Button
                        variant="outline"
                        size="sm"
                        onClick={() =>
                            navigate(
                                `/schedules?department=${schedule.department_id}${isDraft ? '&view=drafts' : ''}`
                            )
                        }
                    >
                        <ArrowLeft size={16} className="mr-2" /> Back
                    </Button>
                    <div>
                        <div className="flex flex-wrap items-center gap-2">
                            <h2 className="text-2xl font-bold">{schedule.title}</h2>
                            {isDraft && <Badge variant="secondary">Draft</Badge>}
                            {/* The snapshot, not a lookup: it keeps reading correctly after
                                the rule is renamed or deleted. */}
                            {schedule.special_service_name && (
                                <Badge variant="warning">{schedule.special_service_name}</Badge>
                            )}
                        </div>
                        <p className="text-muted-foreground text-sm mt-1">
                            {format(new Date(schedule.scheduled_date + 'T00:00:00'), 'PPPP')}
                            {' · '}
                            {schedule.start_time?.slice(0, 5)} – {schedule.end_time?.slice(0, 5)}
                        </p>
                        {/* Read-only: the ladder is chosen at generation and nowhere else, so
                            this is the only place a head can see what a rota will actually send. */}
                        <p className="text-muted-foreground text-xs mt-1">
                            {reminderLadder.length === 0
                                ? 'No reminders'
                                : `Reminders: ${reminderLadder.map(describeLeadTime).join(', ').toLowerCase()}`}
                            {reminderLadder.length > 0 &&
                                schedule.reminder_hour != null &&
                                `, from ${formatReminderHour(schedule.reminder_hour)} (${schedule.reminder_timezone})`}
                        </p>
                    </div>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                    {canManage && isDraft && (
                        <Button
                            onClick={() => {
                                setFinalizeError(null)
                                setFinalizeOpen(true)
                            }}
                        >
                            <Send size={16} className="mr-2" />
                            Finalize
                        </Button>
                    )}
                    {canManage &&
                        !isDraft &&
                        serviceHasHappened &&
                        !takingAttendance &&
                        !attendanceClosed && (
                            <Button onClick={() => setTakingAttendance(true)}>
                                <ClipboardCheck size={16} className="mr-2" />
                                Take Attendance
                            </Button>
                        )}
                    {canManage && attendanceClosed && (
                        <Button variant="outline" onClick={handleReopen} disabled={editBusy}>
                            <RotateCcw size={16} className="mr-2" />
                            Reopen Attendance
                        </Button>
                    )}
                    {canManage && !isDraft && (
                        <Button
                            variant="outline"
                            onClick={() => handleSendReminders(schedule)}
                            disabled={reminderLoading}
                        >
                            <Bell size={16} className="mr-2" />
                            {reminderLoading ? 'Sending...' : 'Send Reminders'}
                        </Button>
                    )}
                </div>
            </div>

            {isDraft && (
                <Alert variant="warning">
                    <p className="text-sm">
                        <span className="font-medium">Draft.</span> Nobody on this rota has been
                        told, and workers cannot see it. Changes here send no texts. Finalize it
                        when it is ready, and everyone on it gets one text.
                    </p>
                </Alert>
            )}

            {/* Who is in charge this month. Read live by month, not stamped on the schedule. */}
            <MonthlyLeadsBanner title={monthlyLeads.title} leads={monthlyLeads.leads} />

            {/* Stats bar */}
            <div className="flex items-center gap-4 p-4 border rounded-lg bg-muted/30">
                <div className="text-center">
                    <p className="text-2xl font-bold">{totalCount}</p>
                    <p className="text-xs text-muted-foreground">Assigned</p>
                </div>
                <div className="text-center">
                    <p className="text-2xl font-bold text-muted-foreground">
                        {formatSlotRange(staffing.min, staffing.max)}
                    </p>
                    <p className="text-xs text-muted-foreground">Wanted</p>
                </div>
                {(takingAttendance || attendanceClosed || counts.present > 0) && (
                    <>
                        <div className="text-center">
                            <p className="text-2xl font-bold">{counts.present}</p>
                            <p className="text-xs text-muted-foreground">Here</p>
                        </div>
                        {counts.absent > 0 && (
                            <div className="text-center">
                                <p className="text-2xl font-bold">{counts.absent}</p>
                                <p className="text-xs text-muted-foreground">Absent</p>
                            </div>
                        )}
                    </>
                )}
                <div className="ml-auto">
                    {staffing.understaffed ? (
                        <UnderstaffedBadge short={staffing.short} />
                    ) : staffing.full ? (
                        <Badge>Fully staffed</Badge>
                    ) : (
                        <Badge variant="secondary">Room for {staffing.max - totalCount} more</Badge>
                    )}
                </div>
            </div>

            {/* Notes */}
            {schedule.notes && (
                <div className="p-4 border rounded-lg bg-muted/20">
                    <p className="text-sm text-muted-foreground">{schedule.notes}</p>
                </div>
            )}

            {/* Reminder feedback */}
            {reminderMessage && (
                <Alert>
                    <p className="text-sm">{reminderMessage}</p>
                </Alert>
            )}

            {/* What an edit went through with anyway. Never red: none of these stopped it, and
                a rota can be both short and correct — the head is being told, not blocked. */}
            {editWarnings.length > 0 && (
                <Alert variant="warning">
                    <ul className="space-y-1 text-sm">
                        {editWarnings.map(warning => (
                            <li key={warning}>{warning}</li>
                        ))}
                    </ul>
                </Alert>
            )}

            {/* A refusal from a path with no dialog in front of it (a removal). The picker
                shows its own, because the dialog covers this. */}
            {editError && !picker && (
                <Alert variant="destructive">
                    <p className="text-sm">{editError}</p>
                </Alert>
            )}

            {/* Assignments */}
            <div className="space-y-3">
                <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                    <div>
                        <h3 className="font-semibold">
                            {takingAttendance
                                ? `${counts.present} of ${counts.assigned} here`
                                : 'Assigned Workers'}
                        </h3>
                        {takingAttendance && untapped.length > 0 && (
                            <p className="text-xs text-muted-foreground">
                                {untapped.length} not tapped yet
                            </p>
                        )}
                    </div>
                    {takingAttendance ? (
                        <div className="flex flex-wrap items-center gap-2">
                            <Button variant="outline" onClick={() => setTakingAttendance(false)}>
                                Stop without finishing
                            </Button>
                            <Button onClick={() => setFinishOpen(true)} disabled={editBusy}>
                                Finish Attendance
                            </Button>
                        </div>
                    ) : (
                        <div className="flex flex-wrap items-center gap-3">
                            <Label className="flex items-center gap-2 cursor-pointer text-sm font-normal">
                                <input
                                    type="checkbox"
                                    checked={showEmptySubteams}
                                    onChange={e => setShowEmptySubteams(e.target.checked)}
                                    className="cursor-pointer"
                                />
                                Show subteams with no assignments
                            </Label>
                            {canManage && (
                                <Button
                                    variant="outline"
                                    size="sm"
                                    disabled={staffing.full}
                                    onClick={() => openPicker({ mode: 'add' })}
                                >
                                    <UserPlus size={16} className="mr-2" />
                                    Add worker
                                </Button>
                            )}
                        </div>
                    )}
                </div>
                {/* On screen rather than in a tooltip: there is no hover on a phone, so a
                    disabled button with no reason beside it is just a broken button. */}
                {canManage && staffing.full && (
                    <p className="text-xs text-muted-foreground">
                        This rota is full at {staffing.max}. Take somebody off to add another.
                    </p>
                )}
                {subteamsLoading ? (
                    <div className="flex items-center justify-center py-8">
                        <p className="text-sm text-muted-foreground">
                            Loading subteam information...
                        </p>
                    </div>
                ) : (
                    <AssignmentsList
                        groupedAssignments={groupedAssignments}
                        onRoleChange={changeAssignmentRole}
                        onMarkHere={canManage && takingAttendance ? handleMarkHere : null}
                        attendanceBusyId={attendanceBusyId}
                        onSwap={
                            canManage && !takingAttendance
                                ? assignment => openPicker({ mode: 'swap', assignment })
                                : null
                        }
                        onRemove={
                            canManage && !takingAttendance
                                ? assignment => {
                                      setEditError(null)
                                      setEditWarnings([])
                                      setRemoveTarget(assignment)
                                  }
                                : null
                        }
                        roles={departmentRoles}
                        canManage={canManage}
                    />
                )}
                {/* Again at the end of the list rather than a sticky footer: position:sticky
                    bottom sits under mobile browser chrome, the same trap min-h-screen has, and
                    a long roster must not make the way out hard to find. */}
                {takingAttendance && assignments.length > 6 && (
                    <div className="flex justify-end">
                        <Button onClick={() => setFinishOpen(true)} disabled={editBusy}>
                            Finish Attendance
                        </Button>
                    </div>
                )}
            </div>

            <FinishAttendanceDialog
                open={finishOpen}
                untapped={untapped}
                busy={editBusy}
                error={editError}
                onCancel={() => setFinishOpen(false)}
                onConfirm={handleFinish}
            />

            <FinalizeDialog
                open={finalizeOpen}
                count={1}
                people={new Set(schedule.schedule_assignments.map(a => a.worker_id)).size}
                busy={finalizeBusy}
                error={finalizeError}
                onCancel={() => setFinalizeOpen(false)}
                onConfirm={async () => {
                    setFinalizeBusy(true)
                    setFinalizeError(null)
                    try {
                        await finalize()
                        setFinalizeOpen(false)
                    } catch (err) {
                        setFinalizeError(
                            err.response?.data?.detail ?? 'Could not finalize this rota'
                        )
                    } finally {
                        setFinalizeBusy(false)
                    }
                }}
            />

            {/* One picker for the whole page, not one per row. */}
            <WorkerPickerDialog
                open={picker !== null}
                onOpenChange={next => !next && setPicker(null)}
                title={picker?.mode === 'swap' ? 'Swap this duty' : 'Add a worker'}
                description={
                    isDraft
                        ? picker?.mode === 'swap'
                            ? `${workerName(picker.assignment)} comes off this date and whoever you pick goes on. Nobody is texted while this is a draft.`
                            : 'Whoever you pick goes on this date. Nobody is texted while this is a draft.'
                        : picker?.mode === 'swap'
                          ? `${workerName(picker.assignment)} comes off this date and whoever you pick goes on. Both of them get a text.`
                          : 'Whoever you pick goes on this date and gets a text straight away.'
                }
                candidates={candidates}
                loading={candidatesLoading}
                busy={editBusy}
                error={editError}
                onPick={handlePick}
            />

            {/* Its own dialog rather than window.confirm: this sends a text, and every message
                that costs money gets a button somebody chose to press. */}
            <Dialog
                open={removeTarget !== null}
                onOpenChange={next => !editBusy && !next && setRemoveTarget(null)}
            >
                <DialogContent className="sm:max-w-md">
                    <DialogHeader>
                        <DialogTitle>
                            Take {removeTarget ? workerName(removeTarget) : 'this worker'} off?
                        </DialogTitle>
                        <DialogDescription>
                            {isDraft
                                ? 'They come off this date. Nobody is texted while this is a draft.'
                                : 'They come off this date and get a text saying so. The rota keeps every other change you have made to it.'}
                        </DialogDescription>
                    </DialogHeader>

                    {editError && (
                        <Alert variant="destructive">
                            <p className="text-sm">{editError}</p>
                        </Alert>
                    )}

                    <DialogFooter>
                        <Button
                            variant="outline"
                            disabled={editBusy}
                            onClick={() => setRemoveTarget(null)}
                        >
                            Cancel
                        </Button>
                        <Button variant="destructive" disabled={editBusy} onClick={handleRemove}>
                            {editBusy ? 'Removing...' : isDraft ? 'Remove' : 'Remove and text them'}
                        </Button>
                    </DialogFooter>
                </DialogContent>
            </Dialog>
        </div>
    )
}

/** An assignment's worker as a person reads it, or a neutral fallback if the embed is missing. */
const workerName = assignment =>
    assignment?.workers
        ? `${assignment.workers.first_name} ${assignment.workers.last_name}`
        : 'this worker'
