import { useState } from 'react'
import { format, startOfToday } from 'date-fns'
import { CalendarIcon } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Alert } from '@/components/ui/alert'
import { Calendar } from '@/components/ui/calendar'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import {
    Select,
    SelectContent,
    SelectItem,
    SelectTrigger,
    SelectValue,
} from '@/components/ui/select'
import { cn } from '@/lib/utils'
import { useSubteams } from '@/hooks/useSubteams'
import ReminderLeadTimesField from '@/components/schedules/ReminderLeadTimesField'
import ReminderTimeFields, { reminderTimePayload } from '@/components/schedules/ReminderTimeFields'

const SCOPE_OPTIONS = {
    DEPARTMENT_ONLY: 'department_only',
    DEPARTMENT_ALL: 'department_all',
    SUBTEAM: 'subteam',
}

const defaultForm = {
    title: '',
    scheduled_date: null,
    start_time: '09:00',
    end_time: '11:00',
    notes: '',
    // A ladder now, not a number. One reminder the day before is the shape every existing
    // schedule already has, so it stays the default.
    reminder_days_before: [1],
    // Filled from the server's defaults by ReminderTimeFields; null means "let the server decide".
    reminder_hour: null,
    reminder_timezone: null,
}

export default function GenerateScheduleForm({ departmentId, onSubmit, onCancel }) {
    const { subteams } = useSubteams(departmentId)
    const [form, setForm] = useState(defaultForm)
    const [scope, setScope] = useState(SCOPE_OPTIONS.DEPARTMENT_ONLY)
    const [selectedSubteamId, setSelectedSubteamId] = useState('')
    const [loading, setLoading] = useState(false)
    const [error, setError] = useState(null)
    const [calendarOpen, setCalendarOpen] = useState(false)

    const handleChange = e => {
        const { name, value } = e.target
        setForm(prev => ({ ...prev, [name]: value }))
    }

    const handleScopeChange = value => {
        setScope(value)
        // Reset subteam selection when switching away from subteam scope
        if (value !== SCOPE_OPTIONS.SUBTEAM) {
            setSelectedSubteamId('')
        }
    }

    const handleSubmit = async e => {
        e?.preventDefault()
        if (!form.title.trim()) return setError('Title is required')
        if (!form.scheduled_date) return setError('Date is required')
        if (!form.start_time || !form.end_time) return setError('Start and end time are required')
        if (scope === SCOPE_OPTIONS.SUBTEAM && !selectedSubteamId) {
            return setError('Please select a subteam')
        }

        setError(null)
        setLoading(true)

        try {
            await onSubmit({
                department_id: departmentId,
                scope: scope,
                subteam_id: scope === SCOPE_OPTIONS.SUBTEAM ? selectedSubteamId : null,
                title: form.title,
                scheduled_date: format(form.scheduled_date, 'yyyy-MM-dd'),
                start_time: form.start_time + ':00',
                end_time: form.end_time + ':00',
                notes: form.notes || null,
                reminder_days_before: form.reminder_days_before,
                ...reminderTimePayload(form),
            })
        } catch (err) {
            setError(err.response?.data?.detail ?? 'Failed to generate schedule')
        } finally {
            setLoading(false)
        }
    }

    return (
        <form onSubmit={handleSubmit} className="space-y-4">
            {error && (
                <Alert variant="destructive">
                    <p className="text-sm">{error}</p>
                </Alert>
            )}

            {/* Title */}
            <div className="space-y-2">
                <Label htmlFor="title">Title</Label>
                <Input
                    id="title"
                    name="title"
                    value={form.title}
                    onChange={handleChange}
                    placeholder="e.g. Sunday Morning Service"
                />
            </div>

            {/* Date picker */}
            <div className="space-y-2">
                <Label>Date</Label>
                <Popover open={calendarOpen} onOpenChange={setCalendarOpen}>
                    <PopoverTrigger asChild>
                        <Button
                            type="button"
                            variant="outline"
                            className={cn(
                                'w-full justify-start text-left font-normal',
                                !form.scheduled_date && 'text-muted-foreground'
                            )}
                        >
                            <CalendarIcon size={16} className="mr-2" />
                            {form.scheduled_date
                                ? format(form.scheduled_date, 'PPP')
                                : 'Pick a date'}
                        </Button>
                    </PopoverTrigger>
                    <PopoverContent className="w-auto p-0" align="start">
                        <Calendar
                            mode="single"
                            selected={form.scheduled_date}
                            onSelect={date => {
                                setForm(prev => ({ ...prev, scheduled_date: date }))
                                setCalendarOpen(false)
                            }}
                            disabled={date => date < startOfToday()}
                            initialFocus
                        />
                    </PopoverContent>
                </Popover>
            </div>

            {/* Start and end time */}
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <div className="space-y-2">
                    <Label htmlFor="start_time">Start time</Label>
                    <Input
                        id="start_time"
                        name="start_time"
                        type="time"
                        value={form.start_time}
                        onChange={handleChange}
                    />
                </div>
                <div className="space-y-2">
                    <Label htmlFor="end_time">End time</Label>
                    <Input
                        id="end_time"
                        name="end_time"
                        type="time"
                        value={form.end_time}
                        onChange={handleChange}
                    />
                </div>
            </div>

            {/* Scope selector */}
            <div className="space-y-2">
                <Label htmlFor="scope">Schedule scope</Label>
                <Select value={scope} onValueChange={handleScopeChange}>
                    <SelectTrigger id="scope">
                        <SelectValue placeholder="Select scope" />
                    </SelectTrigger>
                    <SelectContent>
                        <SelectItem value={SCOPE_OPTIONS.DEPARTMENT_ONLY}>
                            Department only (workers not in subteams)
                        </SelectItem>
                        {subteams.length > 0 && (
                            <>
                                <SelectItem value={SCOPE_OPTIONS.DEPARTMENT_ALL}>
                                    All workers (entire department)
                                </SelectItem>
                                <SelectItem value={SCOPE_OPTIONS.SUBTEAM}>
                                    Specific subteam
                                </SelectItem>
                            </>
                        )}
                    </SelectContent>
                </Select>
                {scope === SCOPE_OPTIONS.DEPARTMENT_ONLY && (
                    <p className="text-xs text-muted-foreground">
                        Schedules only workers assigned to the department (not in any subteam)
                    </p>
                )}
                {scope === SCOPE_OPTIONS.DEPARTMENT_ALL && (
                    <p className="text-xs text-muted-foreground">
                        Includes all workers in the department (both subteam and department-only
                        workers)
                    </p>
                )}
            </div>

            {/* Subteam selector — only shown when scope is SUBTEAM */}
            {scope === SCOPE_OPTIONS.SUBTEAM && subteams.length > 0 && (
                <div className="space-y-2">
                    <Label htmlFor="subteam">Subteam</Label>
                    <Select value={selectedSubteamId} onValueChange={setSelectedSubteamId}>
                        <SelectTrigger id="subteam">
                            <SelectValue placeholder="Select a subteam" />
                        </SelectTrigger>
                        <SelectContent>
                            {subteams.map(s => (
                                <SelectItem key={s.id} value={s.id}>
                                    {s.name}
                                </SelectItem>
                            ))}
                        </SelectContent>
                    </Select>
                </div>
            )}

            {/* Reminder ladder */}
            <ReminderLeadTimesField
                id="reminder_days_before"
                value={form.reminder_days_before}
                onChange={days => setForm(prev => ({ ...prev, reminder_days_before: days }))}
            />

            <ReminderTimeFields
                hour={form.reminder_hour}
                timezone={form.reminder_timezone}
                onChange={time => setForm(prev => ({ ...prev, ...time }))}
            />

            {/* Notes */}
            <div className="space-y-2">
                <Label htmlFor="notes">Notes (optional)</Label>
                <Input
                    id="notes"
                    name="notes"
                    value={form.notes}
                    onChange={handleChange}
                    placeholder="Any additional information"
                />
            </div>

            <div className="flex justify-end gap-2 pt-2">
                <Button type="button" variant="outline" onClick={onCancel} disabled={loading}>
                    Cancel
                </Button>
                <Button type="submit" disabled={loading}>
                    {loading ? 'Generating...' : 'Generate Schedule'}
                </Button>
            </div>
        </form>
    )
}
