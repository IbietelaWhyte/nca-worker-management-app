import { useEffect, useMemo, useState } from 'react'
import { Label } from '@/components/ui/label'
import {
    Select,
    SelectContent,
    SelectItem,
    SelectTrigger,
    SelectValue,
} from '@/components/ui/select'
import { getReminderOptions } from '@/api/schedules'

/**
 * An hour as the SMS writes times: 24-hour, zero-padded. "18:00" rather than "6 PM" so the form,
 * the schedule header and the text the worker receives all read the same.
 *
 * @param {number} hour
 * @returns {string}
 */
export const formatReminderHour = hour => `${String(hour).padStart(2, '0')}:00`

/**
 * The reminder fields for a generate request, or nothing while they are still null so the
 * server applies its own defaults rather than receiving a null it would refuse.
 *
 * @param {{reminder_hour: number|null, reminder_timezone: string|null}} form
 * @returns {object}
 */
export const reminderTimePayload = ({ reminder_hour, reminder_timezone }) => ({
    ...(reminder_hour != null ? { reminder_hour } : {}),
    ...(reminder_timezone ? { reminder_timezone } : {}),
})

/**
 * Every IANA zone the browser knows, with `pinned` first. Falls back to just `pinned` on a browser
 * without `Intl.supportedValuesOf`; the server validates the name either way.
 *
 * @param {string} pinned
 * @returns {string[]}
 */
const timezoneList = pinned => {
    let all = []
    try {
        all = Intl.supportedValuesOf('timeZone')
    } catch {
        all = []
    }
    return [pinned, ...all.filter(tz => tz !== pinned)]
}

/**
 * When in the day a rota's reminders go out: a whole hour, in a chosen zone.
 *
 * Sits beside `ReminderLeadTimesField` in both generators. The window and defaults come from the
 * server (`GET /schedules/reminder-options`) so the 07:00-21:00 limit is defined once, in Settings.
 *
 * The parent starts both values as null. Once the options load this fills in the defaults; if they
 * never load the parent sends nothing and the server applies the same defaults itself.
 *
 * @param {object} props
 * @param {number|null} props.hour - Local hour, or null until defaults load.
 * @param {string|null} props.timezone - IANA zone, or null until defaults load.
 * @param {(next: {reminder_hour: number, reminder_timezone: string}) => void} props.onChange
 */
export default function ReminderTimeFields({ hour, timezone, onChange }) {
    const [options, setOptions] = useState(null)

    useEffect(() => {
        let cancelled = false
        getReminderOptions()
            .then(({ data }) => {
                if (cancelled) return
                setOptions(data)
                if (hour == null || timezone == null) {
                    onChange({
                        reminder_hour: hour ?? data.default_hour,
                        reminder_timezone: timezone ?? data.default_timezone,
                    })
                }
            })
            .catch(() => {
                // Leave the fields hidden; the server's defaults apply.
            })
        return () => {
            cancelled = true
        }
        // Only on mount: the window does not change while a dialog is open.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [])

    const hours = useMemo(() => {
        if (!options) return []
        const list = []
        for (let h = options.earliest_hour; h <= options.latest_hour; h++) list.push(h)
        return list
    }, [options])

    const zones = useMemo(() => (options ? timezoneList(options.default_timezone) : []), [options])

    if (!options || hour == null || timezone == null) return null

    return (
        <div className="space-y-2">
            <div className="grid gap-3 sm:grid-cols-[8rem_1fr]">
                <div className="space-y-2">
                    <Label htmlFor="reminder-hour">Reminder time</Label>
                    <Select
                        value={String(hour)}
                        onValueChange={v =>
                            onChange({ reminder_hour: Number(v), reminder_timezone: timezone })
                        }
                    >
                        <SelectTrigger id="reminder-hour" className="text-base sm:text-sm">
                            <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                            {hours.map(h => (
                                <SelectItem key={h} value={String(h)}>
                                    {formatReminderHour(h)}
                                </SelectItem>
                            ))}
                        </SelectContent>
                    </Select>
                </div>
                <div className="min-w-0 space-y-2">
                    <Label htmlFor="reminder-timezone">Timezone</Label>
                    <Select
                        value={timezone}
                        onValueChange={v => onChange({ reminder_hour: hour, reminder_timezone: v })}
                    >
                        <SelectTrigger
                            id="reminder-timezone"
                            className="w-full text-base sm:text-sm"
                        >
                            <SelectValue />
                        </SelectTrigger>
                        <SelectContent className="max-h-72">
                            {zones.map(tz => (
                                <SelectItem key={tz} value={tz}>
                                    {tz === options.default_timezone ? `${tz} (church)` : tz}
                                </SelectItem>
                            ))}
                        </SelectContent>
                    </Select>
                </div>
            </div>
            <p className="text-xs text-muted-foreground">
                Reminder texts go out from this time on each reminder day. Times are limited to{' '}
                {formatReminderHour(options.earliest_hour)}–
                {formatReminderHour(options.latest_hour)}.
            </p>
        </div>
    )
}
