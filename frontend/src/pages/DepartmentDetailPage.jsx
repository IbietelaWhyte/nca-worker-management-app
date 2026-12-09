import { Fragment, useState } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { useDepartmentDetail } from '@/hooks/useDepartmentDetail'
import { useWorkers } from '@/hooks/useWorkers'
import { useSubteams } from '@/hooks/useSubteams'
import { useRoles } from '@/hooks/useRoles'
import { useAuth } from '@/context/AuthContext'
import SubteamForm from '@/components/subteams/SubteamForm'
import RoleForm from '@/components/roles/RoleForm'
import CsvImportDialog from '@/components/departments/CsvImportDialog'
import AvailabilityPromptDialog from '@/components/departments/AvailabilityPromptDialog'
import MonthlyLeadsPanel from '@/components/departments/MonthlyLeadsPanel'
import SmsBlockedBadge from '@/components/workers/SmsBlockedBadge'
import {
    getSubteamWithWorkers,
    assignWorkersToSubteam,
    unassignWorkerFromSubteam,
} from '@/api/subteams'
import { assignWorkerRole, unassignWorkerRole } from '@/api/roles'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { Alert } from '@/components/ui/alert'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import {
    Table,
    TableBody,
    TableCell,
    TableHead,
    TableHeader,
    TableRow,
} from '@/components/ui/table'
import {
    Select,
    SelectContent,
    SelectItem,
    SelectTrigger,
    SelectValue,
} from '@/components/ui/select'
import {
    Dialog,
    DialogContent,
    DialogFooter,
    DialogHeader,
    DialogTitle,
} from '@/components/ui/dialog'
import {
    ArrowLeft,
    UserPlus,
    UserMinus,
    Crown,
    Plus,
    Pencil,
    Trash2,
    Users,
    ChevronRight,
    ChevronDown,
    Upload,
    CalendarClock,
    Download,
    Search,
} from 'lucide-react'
import { describeRoleRequirements, formatSlotRange } from '@/lib/staffing'
import { downloadCsv, slug, toCsv } from '@/lib/csv'
import { toMemberCsv } from '@/lib/workerExport'
import { format } from 'date-fns'

// Radix Select disallows an empty-string value, so use a sentinel for "no role".
const NO_ROLE = '__none__'

export default function DepartmentDetailPage() {
    const { id } = useParams()
    const navigate = useNavigate()
    const { isAdmin, isDepartmentHead, role } = useAuth()

    // Members
    const {
        department,
        loading: deptLoading,
        error: deptError,
        addMember,
        removeMember,
        assignHod,
        setMembersSubteam,
        refetch,
    } = useDepartmentDetail(id)
    const { workers } = useWorkers()

    // Subteams
    const {
        subteams,
        loading: subteamsLoading,
        addSubteam,
        editSubteam,
        setRoleRequirements,
        removeSubteam,
    } = useSubteams(id)

    // Roles
    const { roles, loading: rolesLoading, addRole, editRole, removeRole } = useRoles(id)

    // Member dialog state
    const [addMemberOpen, setAddMemberOpen] = useState(false)
    const [csvImportOpen, setCsvImportOpen] = useState(false)
    const [availabilityPromptOpen, setAvailabilityPromptOpen] = useState(false)
    const [memberActionLoading, setMemberActionLoading] = useState(null)

    // Subteam dialog state
    const [subteamDialogOpen, setSubteamDialogOpen] = useState(false)
    const [editingSubteam, setEditingSubteam] = useState(null)
    const [subteamActionLoading, setSubteamActionLoading] = useState(null)

    // Subteam worker management state
    const [expandedSubteamId, setExpandedSubteamId] = useState(null)
    const [subteamWorkers, setSubteamWorkers] = useState([])
    const [loadingSubteamWorkers, setLoadingSubteamWorkers] = useState(false)
    const [addSubteamMemberOpen, setAddSubteamMemberOpen] = useState(false)
    const [selectedSubteam, setSelectedSubteam] = useState(null)
    const [subteamMemberActionLoading, setSubteamMemberActionLoading] = useState(null)
    // Workers picked in the add-member dialog, assigned together on Submit
    const [pendingSubteamWorkerIds, setPendingSubteamWorkerIds] = useState([])
    const [submittingSubteamMembers, setSubteamMembersSubmitting] = useState(false)

    // Role dialog + inline assignment state
    const [roleDialogOpen, setRoleDialogOpen] = useState(false)
    const [editingRole, setEditingRole] = useState(null)
    const [roleActionLoading, setRoleActionLoading] = useState(null)
    const [memberRoleLoading, setMemberRoleLoading] = useState(null)

    const canManage = isAdmin || isDepartmentHead
    const showMonthlyLeads = canManage && Boolean(department?.monthly_lead_title)

    // Every word must match one of the fields, so "john usher" finds John on the ushers. Client-side
    // because the department already arrives with every member; a team is tens of people, not
    // thousands.
    // A subteam member as the department knows them, which is the record that carries their
    // role. Read off the department's own member list, the one the Members tab edits, so the
    // two cannot disagree.
    const memberById = new Map((department?.workers ?? []).map(worker => [worker.id, worker]))
    const [memberSearch, setMemberSearch] = useState('')
    const searchWords = memberSearch.toLowerCase().split(/\s+/).filter(Boolean)
    const visibleMembers = (department?.workers ?? []).filter(worker => {
        const haystack = [
            worker.first_name,
            worker.last_name,
            worker.email,
            worker.phone,
            worker.department_role?.name,
            worker.subteam?.name,
        ]
            .filter(Boolean)
            .join(' ')
            .toLowerCase()
        return searchWords.every(word => haystack.includes(word))
    })

    // Workers not already in this department
    const memberIds = new Set(department?.workers?.map(w => w.id) ?? [])
    const availableWorkers = workers.filter(w => !memberIds.has(w.id) && w.is_active)

    // Member handlers
    const handleExportMembers = () => {
        const { headers, rows } = toMemberCsv(department, department.workers)
        downloadCsv(
            `${slug(department.name)}-members-${format(new Date(), 'yyyy-MM-dd')}.csv`,
            toCsv(headers, rows)
        )
    }

    const handleAddMember = async workerId => {
        setMemberActionLoading(workerId)
        try {
            await addMember(workerId)
            setAddMemberOpen(false)
        } finally {
            setMemberActionLoading(null)
        }
    }

    const handleRemoveMember = async worker => {
        if (!confirm(`Remove ${worker.first_name} ${worker.last_name} from this department?`))
            return
        setMemberActionLoading(worker.id)
        try {
            await removeMember(worker.id)
        } finally {
            setMemberActionLoading(null)
        }
    }

    const handleAssignHod = async worker => {
        if (!confirm(`Set ${worker.first_name} ${worker.last_name} as Head of Department?`)) return
        setMemberActionLoading(worker.id)
        try {
            await assignHod(worker.id)
        } finally {
            setMemberActionLoading(null)
        }
    }

    // Subteam handlers
    const handleOpenCreateSubteam = () => {
        setEditingSubteam(null)
        setSubteamDialogOpen(true)
    }

    const handleOpenEditSubteam = subteam => {
        setEditingSubteam(subteam)
        setSubteamDialogOpen(true)
    }

    const handleSubteamSubmit = async (formData, requirements) => {
        const saved = editingSubteam
            ? await editSubteam(editingSubteam.id, formData)
            : await addSubteam(formData)
        // If the requirements then fail, the form stays open on the subteam that now exists, so
        // pressing Save again updates it instead of creating a second one.
        setEditingSubteam({ ...saved, role_requirements: editingSubteam?.role_requirements })

        const before = JSON.stringify(
            [...(editingSubteam?.role_requirements ?? [])]
                .map(r => [r.department_role_id, r.min_count])
                .sort()
        )
        const after = JSON.stringify(
            requirements.map(r => [r.department_role_id, r.min_count]).sort()
        )
        if (before !== after) {
            await setRoleRequirements(saved.id, requirements)
        }
        setSubteamDialogOpen(false)
        setEditingSubteam(null)
    }

    const handleDeleteSubteam = async subteam => {
        if (!confirm(`Delete subteam "${subteam.name}"? This cannot be undone.`)) return
        setSubteamActionLoading(subteam.id)
        try {
            await removeSubteam(subteam.id)
        } finally {
            setSubteamActionLoading(null)
        }
    }

    // Subteam worker handlers
    const handleToggleSubteamExpansion = async subteamId => {
        if (expandedSubteamId === subteamId) {
            // Collapse
            setExpandedSubteamId(null)
            setSubteamWorkers([])
        } else {
            // Expand and fetch workers
            setExpandedSubteamId(subteamId)
            setLoadingSubteamWorkers(true)
            try {
                const response = await getSubteamWithWorkers(subteamId)
                setSubteamWorkers(response.data || [])
            } catch (error) {
                console.error('Failed to load subteam workers:', error)
                setSubteamWorkers([])
            } finally {
                setLoadingSubteamWorkers(false)
            }
        }
    }

    const reloadExpandedSubteamWorkers = async () => {
        if (!expandedSubteamId) return
        const response = await getSubteamWithWorkers(expandedSubteamId)
        setSubteamWorkers(response.data || [])
    }

    const handleOpenAddSubteamMember = subteam => {
        setSelectedSubteam(subteam)
        setPendingSubteamWorkerIds([])
        setAddSubteamMemberOpen(true)
    }

    const handleAddSubteamMemberOpenChange = open => {
        setAddSubteamMemberOpen(open)
        if (!open) setPendingSubteamWorkerIds([])
    }

    const togglePendingSubteamWorker = workerId => {
        setPendingSubteamWorkerIds(prev =>
            prev.includes(workerId) ? prev.filter(id => id !== workerId) : [...prev, workerId]
        )
    }

    const handleSubmitSubteamMembers = async () => {
        if (!selectedSubteam || pendingSubteamWorkerIds.length === 0) return
        setSubteamMembersSubmitting(true)
        try {
            await assignWorkersToSubteam(selectedSubteam.id, pendingSubteamWorkerIds)
            setMembersSubteam(pendingSubteamWorkerIds, selectedSubteam)
            // The expanded row may be this subteam or one somebody just moved out of; either way
            // its member list has changed.
            await reloadExpandedSubteamWorkers()
            handleAddSubteamMemberOpenChange(false)
        } catch (error) {
            console.error('Failed to add workers to subteam:', error)
            alert(error.response?.data?.detail || 'Failed to add workers to subteam')
        } finally {
            setSubteamMembersSubmitting(false)
        }
    }

    const handleRemoveSubteamMember = async (subteam, worker) => {
        if (
            !confirm(
                `Remove ${worker.first_name} ${worker.last_name} from subteam "${subteam.name}"?`
            )
        )
            return
        setSubteamMemberActionLoading(worker.id)
        try {
            await unassignWorkerFromSubteam(subteam.id, worker.id)
            setMembersSubteam([worker.id], null)
            await reloadExpandedSubteamWorkers()
        } catch (error) {
            console.error('Failed to remove worker from subteam:', error)
            alert(error.response?.data?.detail || 'Failed to remove worker from subteam')
        } finally {
            setSubteamMemberActionLoading(null)
        }
    }

    // Role handlers
    const handleOpenCreateRole = () => {
        setEditingRole(null)
        setRoleDialogOpen(true)
    }

    const handleOpenEditRole = roleToEdit => {
        setEditingRole(roleToEdit)
        setRoleDialogOpen(true)
    }

    const handleRoleSubmit = async formData => {
        if (editingRole) {
            await editRole(editingRole.id, formData)
        } else {
            await addRole(formData)
        }
        setRoleDialogOpen(false)
        setEditingRole(null)
    }

    const handleDeleteRole = async roleToDelete => {
        if (!confirm(`Delete role "${roleToDelete.name}"? This cannot be undone.`)) return
        setRoleActionLoading(roleToDelete.id)
        try {
            await removeRole(roleToDelete.id)
        } finally {
            setRoleActionLoading(null)
        }
    }

    // Set or clear a member's standing department role from the Members tab.
    const handleMemberRoleChange = async (worker, value) => {
        setMemberRoleLoading(worker.id)
        try {
            if (value === NO_ROLE) {
                if (worker.department_role) {
                    await unassignWorkerRole(worker.department_role.id, worker.id)
                }
            } else {
                await assignWorkerRole(value, worker.id)
            }
            await refetch()
        } catch (error) {
            console.error('Failed to update member role:', error)
            alert(error.response?.data?.detail || 'Failed to update role')
        } finally {
            setMemberRoleLoading(null)
        }
    }

    // The role picker for a subteam's member rows. `member` is the department's record of the
    // worker, since that is what carries the current role.
    const renderSubteamMemberRoleSelect = (member, triggerClassName) => (
        <Select
            value={member.department_role?.id ?? NO_ROLE}
            onValueChange={value => handleMemberRoleChange(member, value)}
            disabled={memberRoleLoading === member.id || roles.length === 0}
        >
            <SelectTrigger size="sm" className={triggerClassName}>
                <SelectValue placeholder={roles.length === 0 ? 'No roles defined' : 'No role'} />
            </SelectTrigger>
            <SelectContent>
                <SelectItem value={NO_ROLE}>No role</SelectItem>
                {roles.map(r => (
                    <SelectItem key={r.id} value={r.id}>
                        {r.name}
                    </SelectItem>
                ))}
            </SelectContent>
        </Select>
    )

    // Only the first load of a department replaces the page. A refetch after a change must
    // not: swapping the page out unmounts the tabs, which then come back on Members.
    if (deptLoading && department?.id !== id) {
        return (
            <div className="flex items-center justify-center h-64">
                <p className="text-muted-foreground">Loading department...</p>
            </div>
        )
    }

    if (deptError) {
        return (
            <div className="space-y-4">
                <Button variant="outline" onClick={() => navigate('/departments')}>
                    <ArrowLeft size={16} className="mr-2" /> Back
                </Button>
                <Alert variant="destructive">
                    <p className="text-sm">{deptError}</p>
                </Alert>
            </div>
        )
    }

    return (
        <div className="space-y-6">
            {/* Header */}
            <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between sm:gap-4">
                <div className="flex items-center gap-4">
                    <Button variant="outline" size="sm" onClick={() => navigate('/departments')}>
                        <ArrowLeft size={16} className="mr-2" /> Back
                    </Button>
                    <div>
                        <h2 className="text-2xl font-bold">{department.name}</h2>
                        {department.description && (
                            <p className="text-muted-foreground text-sm mt-1">
                                {department.description}
                            </p>
                        )}
                    </div>
                </div>
                {canManage && (
                    <Button variant="outline" onClick={() => setAvailabilityPromptOpen(true)}>
                        <CalendarClock size={16} className="mr-2" />
                        Prompt for Availability
                    </Button>
                )}
            </div>

            {/* Tabs */}
            <Tabs defaultValue="members">
                <TabsList className="max-w-full overflow-x-auto">
                    <TabsTrigger value="members">
                        Members
                        <Badge variant="secondary" className="ml-2 text-xs">
                            {department.workers?.length ?? 0}
                        </Badge>
                    </TabsTrigger>
                    <TabsTrigger value="subteams">
                        Subteams
                        {subteams.length > 0 && (
                            <Badge variant="secondary" className="ml-2 text-xs">
                                {subteams.length}
                            </Badge>
                        )}
                    </TabsTrigger>
                    <TabsTrigger value="roles">
                        Roles
                        {roles.length > 0 && (
                            <Badge variant="secondary" className="ml-2 text-xs">
                                {roles.length}
                            </Badge>
                        )}
                    </TabsTrigger>
                    {/* Only for a department that has turned monthly leads on, by giving them a
                        title on the department itself. */}
                    {showMonthlyLeads && (
                        <TabsTrigger value="monthly-leads">
                            {department.monthly_lead_title}
                        </TabsTrigger>
                    )}
                </TabsList>

                {/* Members tab */}
                <TabsContent value="members" className="mt-4">
                    <div className="space-y-4">
                        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                            <p className="text-sm text-muted-foreground">
                                {searchWords.length > 0
                                    ? `${visibleMembers.length} of ${department.workers.length} workers match`
                                    : `${department.workers?.length ?? 0} workers in this department`}
                            </p>
                            <div className="flex flex-wrap items-center gap-2">
                                {canManage && department.workers?.length > 0 && (
                                    <Button
                                        variant="outline"
                                        size="sm"
                                        onClick={handleExportMembers}
                                    >
                                        <Download size={16} className="mr-2" /> Export CSV
                                    </Button>
                                )}
                                {department.workers?.length > 0 && (
                                    <div className="relative w-full sm:w-64">
                                        <Search
                                            size={16}
                                            className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground"
                                        />
                                        <Input
                                            value={memberSearch}
                                            onChange={e => setMemberSearch(e.target.value)}
                                            placeholder="Search name, phone, role…"
                                            aria-label="Search members"
                                            className="h-11 pl-9 sm:h-9"
                                        />
                                    </div>
                                )}
                                {canManage && (
                                    <Button
                                        variant="outline"
                                        size="sm"
                                        onClick={() => setCsvImportOpen(true)}
                                    >
                                        <Upload size={16} className="mr-2" /> Import CSV
                                    </Button>
                                )}
                                <Button size="sm" onClick={() => setAddMemberOpen(true)}>
                                    <UserPlus size={16} className="mr-2" /> Add Member
                                </Button>
                            </div>
                        </div>

                        {!department.workers || department.workers.length === 0 ? (
                            <div className="flex flex-col items-center justify-center h-40 border rounded-lg">
                                <Users size={24} className="text-muted-foreground mb-2" />
                                <p className="text-muted-foreground text-sm">No members yet</p>
                                <Button
                                    variant="outline"
                                    size="sm"
                                    className="mt-3"
                                    onClick={() => setAddMemberOpen(true)}
                                >
                                    Add first member
                                </Button>
                            </div>
                        ) : visibleMembers.length === 0 ? (
                            <div className="flex flex-col items-center justify-center h-32 border rounded-lg">
                                <p className="text-muted-foreground text-sm">
                                    No members match “{memberSearch.trim()}”
                                </p>
                                <Button
                                    variant="outline"
                                    size="sm"
                                    className="mt-3"
                                    onClick={() => setMemberSearch('')}
                                >
                                    Clear search
                                </Button>
                            </div>
                        ) : (
                            <div className="hidden border rounded-lg overflow-hidden md:block">
                                <Table>
                                    <TableHeader>
                                        <TableRow>
                                            <TableHead>Name</TableHead>
                                            <TableHead>Email</TableHead>
                                            <TableHead>Role</TableHead>
                                            <TableHead className="text-right">Actions</TableHead>
                                        </TableRow>
                                    </TableHeader>
                                    <TableBody>
                                        {visibleMembers.map(worker => {
                                            const isHod = worker.id === department.hod_id
                                            return (
                                                <TableRow key={worker.id}>
                                                    <TableCell className="font-medium">
                                                        <div className="flex items-center gap-2">
                                                            {worker.first_name} {worker.last_name}
                                                            {isHod && (
                                                                <Badge
                                                                    variant="default"
                                                                    className="text-xs"
                                                                >
                                                                    <Crown
                                                                        size={10}
                                                                        className="mr-1"
                                                                    />{' '}
                                                                    HOD
                                                                </Badge>
                                                            )}
                                                            <SmsBlockedBadge
                                                                worker={worker}
                                                                className="text-xs"
                                                            />
                                                        </div>
                                                    </TableCell>
                                                    <TableCell>{worker.email}</TableCell>
                                                    <TableCell>
                                                        {canManage ? (
                                                            <Select
                                                                value={
                                                                    worker.department_role?.id ??
                                                                    NO_ROLE
                                                                }
                                                                onValueChange={value =>
                                                                    handleMemberRoleChange(
                                                                        worker,
                                                                        value
                                                                    )
                                                                }
                                                                disabled={
                                                                    memberRoleLoading ===
                                                                        worker.id ||
                                                                    roles.length === 0
                                                                }
                                                            >
                                                                <SelectTrigger
                                                                    size="sm"
                                                                    className="w-full sm:w-40"
                                                                >
                                                                    <SelectValue
                                                                        placeholder={
                                                                            roles.length === 0
                                                                                ? 'No roles defined'
                                                                                : 'No role'
                                                                        }
                                                                    />
                                                                </SelectTrigger>
                                                                <SelectContent>
                                                                    <SelectItem value={NO_ROLE}>
                                                                        No role
                                                                    </SelectItem>
                                                                    {roles.map(r => (
                                                                        <SelectItem
                                                                            key={r.id}
                                                                            value={r.id}
                                                                        >
                                                                            {r.name}
                                                                        </SelectItem>
                                                                    ))}
                                                                </SelectContent>
                                                            </Select>
                                                        ) : worker.department_role ? (
                                                            <Badge
                                                                variant="secondary"
                                                                className="text-xs"
                                                            >
                                                                {worker.department_role.name}
                                                            </Badge>
                                                        ) : (
                                                            <span className="text-muted-foreground">
                                                                —
                                                            </span>
                                                        )}
                                                    </TableCell>
                                                    <TableCell className="text-right">
                                                        <div className="flex justify-end gap-2">
                                                            {!isHod &&
                                                                (isAdmin || role === 'hod') && (
                                                                    <Button
                                                                        variant="outline"
                                                                        size="sm"
                                                                        disabled={
                                                                            memberActionLoading ===
                                                                            worker.id
                                                                        }
                                                                        onClick={() =>
                                                                            handleAssignHod(worker)
                                                                        }
                                                                    >
                                                                        <Crown
                                                                            size={14}
                                                                            className="mr-1"
                                                                        />{' '}
                                                                        Set HOD
                                                                    </Button>
                                                                )}
                                                            {(isAdmin || isDepartmentHead) && (
                                                                <Button
                                                                    variant="outline"
                                                                    size="sm"
                                                                    disabled={
                                                                        memberActionLoading ===
                                                                        worker.id
                                                                    }
                                                                    onClick={() =>
                                                                        handleRemoveMember(worker)
                                                                    }
                                                                    className="text-destructive hover:text-destructive"
                                                                >
                                                                    <UserMinus
                                                                        size={14}
                                                                        className="mr-1"
                                                                    />{' '}
                                                                    Remove
                                                                </Button>
                                                            )}
                                                        </div>
                                                    </TableCell>
                                                </TableRow>
                                            )
                                        })}
                                    </TableBody>
                                </Table>
                            </div>
                        )}

                        {/* Below md the members table becomes a card list. Looking someone up and
                            tapping their email or phone is the realistic phone task here. */}
                        {visibleMembers.length > 0 && (
                            <ul className="space-y-2 md:hidden">
                                {visibleMembers.map(worker => {
                                    const isHod = worker.id === department.hod_id
                                    return (
                                        <li key={worker.id} className="rounded-lg border p-4">
                                            <div className="flex items-center gap-2">
                                                <p className="min-w-0 truncate font-medium">
                                                    {worker.first_name} {worker.last_name}
                                                </p>
                                                {isHod && (
                                                    <Badge
                                                        variant="default"
                                                        className="shrink-0 text-xs"
                                                    >
                                                        <Crown size={10} className="mr-1" /> HOD
                                                    </Badge>
                                                )}
                                                <SmsBlockedBadge
                                                    worker={worker}
                                                    className="shrink-0 text-xs"
                                                />
                                            </div>
                                            <a
                                                href={`mailto:${worker.email}`}
                                                className="block truncate text-sm text-primary underline underline-offset-2"
                                            >
                                                {worker.email}
                                            </a>

                                            <div className="mt-3">
                                                {canManage ? (
                                                    <Select
                                                        value={
                                                            worker.department_role?.id ?? NO_ROLE
                                                        }
                                                        onValueChange={value =>
                                                            handleMemberRoleChange(worker, value)
                                                        }
                                                        disabled={
                                                            memberRoleLoading === worker.id ||
                                                            roles.length === 0
                                                        }
                                                    >
                                                        <SelectTrigger size="sm" className="w-full">
                                                            <SelectValue
                                                                placeholder={
                                                                    roles.length === 0
                                                                        ? 'No roles defined'
                                                                        : 'No role'
                                                                }
                                                            />
                                                        </SelectTrigger>
                                                        <SelectContent>
                                                            <SelectItem value={NO_ROLE}>
                                                                No role
                                                            </SelectItem>
                                                            {roles.map(r => (
                                                                <SelectItem key={r.id} value={r.id}>
                                                                    {r.name}
                                                                </SelectItem>
                                                            ))}
                                                        </SelectContent>
                                                    </Select>
                                                ) : (
                                                    worker.department_role && (
                                                        <Badge
                                                            variant="secondary"
                                                            className="text-xs"
                                                        >
                                                            {worker.department_role.name}
                                                        </Badge>
                                                    )
                                                )}
                                            </div>

                                            {(!isHod && (isAdmin || role === 'hod')) ||
                                            isAdmin ||
                                            isDepartmentHead ? (
                                                <div className="mt-3 flex flex-wrap gap-2">
                                                    {!isHod && (isAdmin || role === 'hod') && (
                                                        <Button
                                                            variant="outline"
                                                            size="sm"
                                                            disabled={
                                                                memberActionLoading === worker.id
                                                            }
                                                            onClick={() => handleAssignHod(worker)}
                                                        >
                                                            <Crown size={14} className="mr-1" /> Set
                                                            HOD
                                                        </Button>
                                                    )}
                                                    {(isAdmin || isDepartmentHead) && (
                                                        <Button
                                                            variant="outline"
                                                            size="sm"
                                                            disabled={
                                                                memberActionLoading === worker.id
                                                            }
                                                            onClick={() =>
                                                                handleRemoveMember(worker)
                                                            }
                                                            className="text-destructive hover:text-destructive"
                                                        >
                                                            <UserMinus size={14} className="mr-1" />{' '}
                                                            Remove
                                                        </Button>
                                                    )}
                                                </div>
                                            ) : null}
                                        </li>
                                    )
                                })}
                            </ul>
                        )}
                    </div>
                </TabsContent>

                {/* Subteams tab */}
                <TabsContent value="subteams" className="mt-4">
                    <div className="space-y-4">
                        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                            <p className="text-sm text-muted-foreground">
                                Subteams allow finer-grained scheduling within this department
                            </p>
                            {(isAdmin || isDepartmentHead) && (
                                <Button size="sm" onClick={handleOpenCreateSubteam}>
                                    <Plus size={16} className="mr-2" /> Add Subteam
                                </Button>
                            )}
                        </div>

                        {subteamsLoading && (
                            <div className="flex items-center justify-center h-32">
                                <p className="text-muted-foreground text-sm">Loading subteams...</p>
                            </div>
                        )}

                        {!subteamsLoading && subteams.length === 0 && (
                            <div className="flex flex-col items-center justify-center h-40 border rounded-lg">
                                <p className="text-muted-foreground text-sm">No subteams yet</p>
                                {(isAdmin || isDepartmentHead) && (
                                    <Button
                                        variant="outline"
                                        size="sm"
                                        className="mt-3"
                                        onClick={handleOpenCreateSubteam}
                                    >
                                        Add first subteam
                                    </Button>
                                )}
                            </div>
                        )}

                        {!subteamsLoading && subteams.length > 0 && (
                            <>
                                <div className="hidden border rounded-lg overflow-hidden md:block">
                                    <Table>
                                        <TableHeader>
                                            <TableRow>
                                                <TableHead className="w-8"></TableHead>
                                                <TableHead>Name</TableHead>
                                                <TableHead>Description</TableHead>
                                                <TableHead>Per service</TableHead>
                                                <TableHead>Members</TableHead>
                                                {(isAdmin || isDepartmentHead) && (
                                                    <TableHead className="text-right">
                                                        Actions
                                                    </TableHead>
                                                )}
                                            </TableRow>
                                        </TableHeader>
                                        <TableBody>
                                            {subteams.map(subteam => {
                                                const isExpanded = expandedSubteamId === subteam.id
                                                const workerCount =
                                                    isExpanded && !loadingSubteamWorkers
                                                        ? subteamWorkers.filter(w => w.worker)
                                                              .length
                                                        : '—'

                                                return (
                                                    <Fragment key={subteam.id}>
                                                        <TableRow
                                                            className="cursor-pointer hover:bg-accent/50"
                                                            onClick={() => {
                                                                handleToggleSubteamExpansion(
                                                                    subteam.id
                                                                )
                                                                setSelectedSubteam(subteam)
                                                            }}
                                                        >
                                                            <TableCell>
                                                                {isExpanded ? (
                                                                    <ChevronDown size={16} />
                                                                ) : (
                                                                    <ChevronRight size={16} />
                                                                )}
                                                            </TableCell>
                                                            <TableCell className="font-medium">
                                                                {subteam.name}
                                                            </TableCell>
                                                            <TableCell className="text-muted-foreground">
                                                                {subteam.description ?? '—'}
                                                            </TableCell>
                                                            <TableCell>
                                                                {subteam.min_workers_per_slot ==
                                                                null ? (
                                                                    <span className="text-muted-foreground text-xs">
                                                                        dept. default
                                                                    </span>
                                                                ) : (
                                                                    formatSlotRange(
                                                                        subteam.min_workers_per_slot,
                                                                        subteam.max_workers_per_slot
                                                                    )
                                                                )}
                                                                {describeRoleRequirements(
                                                                    subteam.role_requirements,
                                                                    roles
                                                                ) && (
                                                                    <p className="text-xs text-muted-foreground">
                                                                        {describeRoleRequirements(
                                                                            subteam.role_requirements,
                                                                            roles
                                                                        )}
                                                                    </p>
                                                                )}
                                                            </TableCell>
                                                            <TableCell>
                                                                <span className="text-sm text-muted-foreground">
                                                                    {loadingSubteamWorkers &&
                                                                    isExpanded
                                                                        ? 'Loading...'
                                                                        : isExpanded
                                                                          ? `${workerCount} ${workerCount === 1 ? 'worker' : 'workers'}`
                                                                          : 'Click to view'}
                                                                </span>
                                                            </TableCell>
                                                            {(isAdmin || isDepartmentHead) && (
                                                                <TableCell
                                                                    className="text-right"
                                                                    onClick={e =>
                                                                        e.stopPropagation()
                                                                    }
                                                                >
                                                                    <div className="flex justify-end gap-2">
                                                                        <Button
                                                                            variant="outline"
                                                                            size="sm"
                                                                            onClick={() => {
                                                                                handleOpenAddSubteamMember(
                                                                                    subteam
                                                                                )
                                                                            }}
                                                                        >
                                                                            <UserPlus
                                                                                size={14}
                                                                                className="mr-1"
                                                                            />{' '}
                                                                            Add Member
                                                                        </Button>
                                                                        <Button
                                                                            variant="outline"
                                                                            size="sm"
                                                                            onClick={() =>
                                                                                handleOpenEditSubteam(
                                                                                    subteam
                                                                                )
                                                                            }
                                                                        >
                                                                            <Pencil
                                                                                size={14}
                                                                                className="mr-1"
                                                                            />{' '}
                                                                            Edit
                                                                        </Button>
                                                                        {isAdmin && (
                                                                            <Button
                                                                                variant="outline"
                                                                                size="sm"
                                                                                disabled={
                                                                                    subteamActionLoading ===
                                                                                    subteam.id
                                                                                }
                                                                                onClick={() =>
                                                                                    handleDeleteSubteam(
                                                                                        subteam
                                                                                    )
                                                                                }
                                                                                className="text-destructive hover:text-destructive"
                                                                            >
                                                                                <Trash2
                                                                                    size={14}
                                                                                    className="mr-1"
                                                                                />{' '}
                                                                                Delete
                                                                            </Button>
                                                                        )}
                                                                    </div>
                                                                </TableCell>
                                                            )}
                                                        </TableRow>

                                                        {/* Expanded row showing workers */}
                                                        {isExpanded && (
                                                            <TableRow>
                                                                <TableCell
                                                                    colSpan={6}
                                                                    className="p-0"
                                                                >
                                                                    <div className="bg-muted/30 p-4 border-t">
                                                                        {loadingSubteamWorkers ? (
                                                                            <div className="flex items-center justify-center py-8">
                                                                                <p className="text-sm text-muted-foreground">
                                                                                    Loading
                                                                                    workers...
                                                                                </p>
                                                                            </div>
                                                                        ) : subteamWorkers.filter(
                                                                              w => w.worker
                                                                          ).length === 0 ? (
                                                                            <div className="flex flex-col items-center justify-center py-8">
                                                                                <p className="text-sm text-muted-foreground">
                                                                                    No workers
                                                                                    assigned to this
                                                                                    subteam yet
                                                                                </p>
                                                                                {(isAdmin ||
                                                                                    isDepartmentHead) && (
                                                                                    <Button
                                                                                        variant="outline"
                                                                                        size="sm"
                                                                                        className="mt-3"
                                                                                        onClick={() =>
                                                                                            handleOpenAddSubteamMember(
                                                                                                subteam
                                                                                            )
                                                                                        }
                                                                                    >
                                                                                        <UserPlus
                                                                                            size={
                                                                                                14
                                                                                            }
                                                                                            className="mr-2"
                                                                                        />
                                                                                        Add first
                                                                                        worker
                                                                                    </Button>
                                                                                )}
                                                                            </div>
                                                                        ) : (
                                                                            <div className="space-y-2">
                                                                                <p className="text-sm font-medium mb-3">
                                                                                    Subteam Members
                                                                                </p>
                                                                                <div className="bg-background border rounded-lg overflow-hidden">
                                                                                    <Table>
                                                                                        <TableHeader>
                                                                                            <TableRow>
                                                                                                <TableHead>
                                                                                                    Name
                                                                                                </TableHead>
                                                                                                <TableHead>
                                                                                                    Email
                                                                                                </TableHead>
                                                                                                <TableHead>
                                                                                                    Role
                                                                                                </TableHead>
                                                                                                {(isAdmin ||
                                                                                                    isDepartmentHead) && (
                                                                                                    <TableHead className="text-right">
                                                                                                        Actions
                                                                                                    </TableHead>
                                                                                                )}
                                                                                            </TableRow>
                                                                                        </TableHeader>
                                                                                        <TableBody>
                                                                                            {subteamWorkers
                                                                                                .filter(
                                                                                                    w =>
                                                                                                        w.worker
                                                                                                )
                                                                                                .map(
                                                                                                    ({
                                                                                                        worker,
                                                                                                    }) => (
                                                                                                        <TableRow
                                                                                                            key={
                                                                                                                worker.id
                                                                                                            }
                                                                                                        >
                                                                                                            <TableCell>
                                                                                                                {
                                                                                                                    worker.first_name
                                                                                                                }{' '}
                                                                                                                {
                                                                                                                    worker.last_name
                                                                                                                }
                                                                                                            </TableCell>
                                                                                                            <TableCell className="text-muted-foreground text-sm">
                                                                                                                {
                                                                                                                    worker.email
                                                                                                                }
                                                                                                            </TableCell>
                                                                                                            <TableCell>
                                                                                                                {canManage &&
                                                                                                                memberById.get(
                                                                                                                    worker.id
                                                                                                                ) ? (
                                                                                                                    renderSubteamMemberRoleSelect(
                                                                                                                        memberById.get(
                                                                                                                            worker.id
                                                                                                                        ),
                                                                                                                        'w-full sm:w-40'
                                                                                                                    )
                                                                                                                ) : memberById.get(
                                                                                                                      worker.id
                                                                                                                  )
                                                                                                                      ?.department_role ? (
                                                                                                                    <Badge
                                                                                                                        variant="secondary"
                                                                                                                        className="text-xs"
                                                                                                                    >
                                                                                                                        {
                                                                                                                            memberById.get(
                                                                                                                                worker.id
                                                                                                                            )
                                                                                                                                .department_role
                                                                                                                                .name
                                                                                                                        }
                                                                                                                    </Badge>
                                                                                                                ) : (
                                                                                                                    <span className="text-muted-foreground">
                                                                                                                        —
                                                                                                                    </span>
                                                                                                                )}
                                                                                                            </TableCell>
                                                                                                            {(isAdmin ||
                                                                                                                isDepartmentHead) && (
                                                                                                                <TableCell className="text-right">
                                                                                                                    <Button
                                                                                                                        variant="outline"
                                                                                                                        size="sm"
                                                                                                                        disabled={
                                                                                                                            subteamMemberActionLoading ===
                                                                                                                            worker.id
                                                                                                                        }
                                                                                                                        onClick={() =>
                                                                                                                            handleRemoveSubteamMember(
                                                                                                                                subteam,
                                                                                                                                worker
                                                                                                                            )
                                                                                                                        }
                                                                                                                        className="text-destructive hover:text-destructive"
                                                                                                                    >
                                                                                                                        <UserMinus
                                                                                                                            size={
                                                                                                                                14
                                                                                                                            }
                                                                                                                            className="mr-1"
                                                                                                                        />
                                                                                                                        Remove
                                                                                                                    </Button>
                                                                                                                </TableCell>
                                                                                                            )}
                                                                                                        </TableRow>
                                                                                                    )
                                                                                                )}
                                                                                        </TableBody>
                                                                                    </Table>
                                                                                </div>
                                                                            </div>
                                                                        )}
                                                                    </div>
                                                                </TableCell>
                                                            </TableRow>
                                                        )}
                                                    </Fragment>
                                                )
                                            })}
                                        </TableBody>
                                    </Table>
                                </div>

                                {/* Below md the same subteams as cards. Six columns, one of them
                                    an expandable row holding a second nested table, cannot survive
                                    a phone — and the expanded members render as a plain list here
                                    rather than a table, so there is no inner scroller either. */}
                                <ul className="space-y-2 md:hidden">
                                    {subteams.map(subteam => {
                                        const isExpanded = expandedSubteamId === subteam.id
                                        const members = subteamWorkers.filter(w => w.worker)
                                        return (
                                            <li key={subteam.id} className="rounded-lg border p-4">
                                                <button
                                                    type="button"
                                                    onClick={() =>
                                                        handleToggleSubteamExpansion(subteam.id)
                                                    }
                                                    className="flex w-full items-start justify-between gap-3 text-left"
                                                >
                                                    <div className="min-w-0">
                                                        <p className="font-medium">
                                                            {subteam.name}
                                                        </p>
                                                        {subteam.description && (
                                                            <p className="truncate text-sm text-muted-foreground">
                                                                {subteam.description}
                                                            </p>
                                                        )}
                                                        <p className="mt-1 text-xs text-muted-foreground">
                                                            {subteam.min_workers_per_slot == null
                                                                ? "Department's numbers per service"
                                                                : `${formatSlotRange(
                                                                      subteam.min_workers_per_slot,
                                                                      subteam.max_workers_per_slot
                                                                  )} per service`}
                                                        </p>
                                                        {describeRoleRequirements(
                                                            subteam.role_requirements,
                                                            roles
                                                        ) && (
                                                            <p className="text-xs text-muted-foreground">
                                                                {describeRoleRequirements(
                                                                    subteam.role_requirements,
                                                                    roles
                                                                )}
                                                            </p>
                                                        )}
                                                    </div>
                                                    {isExpanded ? (
                                                        <ChevronDown
                                                            size={18}
                                                            className="mt-1 shrink-0 text-muted-foreground"
                                                        />
                                                    ) : (
                                                        <ChevronRight
                                                            size={18}
                                                            className="mt-1 shrink-0 text-muted-foreground"
                                                        />
                                                    )}
                                                </button>

                                                {isExpanded &&
                                                    (loadingSubteamWorkers ? (
                                                        <p className="mt-3 text-sm text-muted-foreground">
                                                            Loading workers...
                                                        </p>
                                                    ) : members.length === 0 ? (
                                                        <p className="mt-3 text-sm text-muted-foreground">
                                                            No workers in this subteam yet
                                                        </p>
                                                    ) : (
                                                        <ul className="mt-3 divide-y border-t">
                                                            {members.map(({ worker }) => (
                                                                <li
                                                                    key={worker.id}
                                                                    className="flex flex-wrap items-center justify-between gap-2 py-2"
                                                                >
                                                                    <span className="min-w-0 flex-1 truncate text-sm">
                                                                        {worker.first_name}{' '}
                                                                        {worker.last_name}
                                                                    </span>
                                                                    {!canManage &&
                                                                        memberById.get(worker.id)
                                                                            ?.department_role && (
                                                                            <Badge
                                                                                variant="secondary"
                                                                                className="ml-auto shrink-0 text-xs"
                                                                            >
                                                                                {
                                                                                    memberById.get(
                                                                                        worker.id
                                                                                    )
                                                                                        .department_role
                                                                                        .name
                                                                                }
                                                                            </Badge>
                                                                        )}
                                                                    {canManage && (
                                                                        <Button
                                                                            variant="outline"
                                                                            size="sm"
                                                                            disabled={
                                                                                subteamMemberActionLoading ===
                                                                                worker.id
                                                                            }
                                                                            onClick={() =>
                                                                                handleRemoveSubteamMember(
                                                                                    subteam,
                                                                                    worker
                                                                                )
                                                                            }
                                                                            className="shrink-0 text-destructive hover:text-destructive"
                                                                        >
                                                                            <UserMinus size={14} />
                                                                        </Button>
                                                                    )}
                                                                    {canManage &&
                                                                        memberById.get(
                                                                            worker.id
                                                                        ) && (
                                                                            <div className="w-full">
                                                                                {renderSubteamMemberRoleSelect(
                                                                                    memberById.get(
                                                                                        worker.id
                                                                                    ),
                                                                                    'w-full'
                                                                                )}
                                                                            </div>
                                                                        )}
                                                                </li>
                                                            ))}
                                                        </ul>
                                                    ))}

                                                {canManage && (
                                                    <div className="mt-3 flex flex-wrap gap-2">
                                                        <Button
                                                            variant="outline"
                                                            size="sm"
                                                            onClick={() =>
                                                                handleOpenAddSubteamMember(subteam)
                                                            }
                                                        >
                                                            <UserPlus size={14} className="mr-1" />{' '}
                                                            Add Member
                                                        </Button>
                                                        <Button
                                                            variant="outline"
                                                            size="sm"
                                                            onClick={() =>
                                                                handleOpenEditSubteam(subteam)
                                                            }
                                                        >
                                                            <Pencil size={14} className="mr-1" />{' '}
                                                            Edit
                                                        </Button>
                                                        {isAdmin && (
                                                            <Button
                                                                variant="outline"
                                                                size="sm"
                                                                disabled={
                                                                    subteamActionLoading ===
                                                                    subteam.id
                                                                }
                                                                onClick={() =>
                                                                    handleDeleteSubteam(subteam)
                                                                }
                                                                className="text-destructive hover:text-destructive"
                                                            >
                                                                <Trash2
                                                                    size={14}
                                                                    className="mr-1"
                                                                />{' '}
                                                                Delete
                                                            </Button>
                                                        )}
                                                    </div>
                                                )}
                                            </li>
                                        )
                                    })}
                                </ul>
                            </>
                        )}
                    </div>
                </TabsContent>

                {/* Roles tab */}
                <TabsContent value="roles" className="mt-4">
                    <div className="space-y-4">
                        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                            <p className="text-sm text-muted-foreground">
                                Define functional roles (e.g. Teacher, Helper) and assign them to
                                members on the Members tab
                            </p>
                            {canManage && (
                                <Button size="sm" onClick={handleOpenCreateRole}>
                                    <Plus size={16} className="mr-2" /> Add Role
                                </Button>
                            )}
                        </div>

                        {rolesLoading && (
                            <div className="flex items-center justify-center h-32">
                                <p className="text-muted-foreground text-sm">Loading roles...</p>
                            </div>
                        )}

                        {!rolesLoading && roles.length === 0 && (
                            <div className="flex flex-col items-center justify-center h-40 border rounded-lg">
                                <p className="text-muted-foreground text-sm">No roles yet</p>
                                {canManage && (
                                    <Button
                                        variant="outline"
                                        size="sm"
                                        className="mt-3"
                                        onClick={handleOpenCreateRole}
                                    >
                                        Add first role
                                    </Button>
                                )}
                            </div>
                        )}

                        {!rolesLoading && roles.length > 0 && (
                            <div className="border rounded-lg overflow-hidden">
                                <Table>
                                    <TableHeader>
                                        <TableRow>
                                            <TableHead>Name</TableHead>
                                            <TableHead>Description</TableHead>
                                            {canManage && (
                                                <TableHead className="text-right">
                                                    Actions
                                                </TableHead>
                                            )}
                                        </TableRow>
                                    </TableHeader>
                                    <TableBody>
                                        {roles.map(roleItem => (
                                            <TableRow key={roleItem.id}>
                                                <TableCell className="font-medium">
                                                    {roleItem.name}
                                                </TableCell>
                                                <TableCell className="text-muted-foreground">
                                                    {roleItem.description ?? '—'}
                                                </TableCell>
                                                {canManage && (
                                                    <TableCell className="text-right">
                                                        <div className="flex justify-end gap-2">
                                                            <Button
                                                                variant="outline"
                                                                size="sm"
                                                                onClick={() =>
                                                                    handleOpenEditRole(roleItem)
                                                                }
                                                            >
                                                                <Pencil
                                                                    size={14}
                                                                    className="mr-1"
                                                                />{' '}
                                                                Edit
                                                            </Button>
                                                            <Button
                                                                variant="outline"
                                                                size="sm"
                                                                disabled={
                                                                    roleActionLoading ===
                                                                    roleItem.id
                                                                }
                                                                onClick={() =>
                                                                    handleDeleteRole(roleItem)
                                                                }
                                                                className="text-destructive hover:text-destructive"
                                                            >
                                                                <Trash2
                                                                    size={14}
                                                                    className="mr-1"
                                                                />{' '}
                                                                Delete
                                                            </Button>
                                                        </div>
                                                    </TableCell>
                                                )}
                                            </TableRow>
                                        ))}
                                    </TableBody>
                                </Table>
                            </div>
                        )}
                    </div>
                </TabsContent>
                {showMonthlyLeads && (
                    <TabsContent value="monthly-leads" className="mt-4">
                        <MonthlyLeadsPanel department={department} />
                    </TabsContent>
                )}
            </Tabs>

            {/* CSV import dialog — gated identically to the Import CSV button that opens it */}
            {canManage && (
                <CsvImportDialog
                    open={csvImportOpen}
                    onOpenChange={setCsvImportOpen}
                    departmentId={id}
                    roles={roles}
                    subteams={subteams}
                    onImported={refetch}
                />
            )}

            {/* Availability prompt dialog — gated identically to the button that opens it */}
            {canManage && (
                <AvailabilityPromptDialog
                    open={availabilityPromptOpen}
                    onOpenChange={setAvailabilityPromptOpen}
                    departmentId={id}
                />
            )}

            {/* Add member dialog */}
            <Dialog open={addMemberOpen} onOpenChange={setAddMemberOpen}>
                <DialogContent className="sm:max-w-md">
                    <DialogHeader>
                        <DialogTitle>Add Member</DialogTitle>
                    </DialogHeader>
                    {availableWorkers.length === 0 ? (
                        // This list only offers people who already have a worker profile — for a
                        // head, only those in another department they manage — so someone new
                        // has to be created first, which nothing else on this page says.
                        <div className="space-y-3 py-4 text-center">
                            <p className="text-sm text-muted-foreground">
                                There is nobody you can add yet: everyone with a worker profile
                                {isAdmin ? '' : ' in your departments'} is already a member here.
                            </p>
                            <p className="text-sm text-muted-foreground">
                                To add someone new, create their profile on the Workers page with{' '}
                                <span className="font-medium text-foreground">
                                    Add Worker Profile
                                </span>{' '}
                                and choose{' '}
                                <span className="font-medium text-foreground">
                                    {department.name}
                                </span>{' '}
                                as their department. They will be added here straight away. To add
                                several people at once, use Import CSV instead.
                            </p>
                            <Button variant="outline" onClick={() => navigate('/workers')}>
                                Go to Workers
                            </Button>
                        </div>
                    ) : (
                        <div className="space-y-2 max-h-80 overflow-y-auto">
                            {availableWorkers.map(worker => (
                                <div
                                    key={worker.id}
                                    className="flex items-center justify-between p-3 border rounded-md hover:bg-accent transition-colors"
                                >
                                    <div>
                                        <p className="text-sm font-medium">
                                            {worker.first_name} {worker.last_name}
                                        </p>
                                        <p className="text-xs text-muted-foreground">
                                            {worker.email}
                                        </p>
                                    </div>
                                    <Button
                                        size="sm"
                                        disabled={memberActionLoading === worker.id}
                                        onClick={() => handleAddMember(worker.id)}
                                    >
                                        Add
                                    </Button>
                                </div>
                            ))}
                        </div>
                    )}
                </DialogContent>
            </Dialog>

            {/* Add workers to subteam dialog */}
            <Dialog open={addSubteamMemberOpen} onOpenChange={handleAddSubteamMemberOpenChange}>
                <DialogContent className="sm:max-w-md">
                    <DialogHeader>
                        <DialogTitle>
                            Add Members to {selectedSubteam?.name ?? 'Subteam'}
                        </DialogTitle>
                        <p className="text-sm text-muted-foreground mt-2">
                            Only showing members of {department?.name ?? 'this department'}.
                            Somebody already in another subteam moves across — a worker belongs to
                            one subteam per department.
                        </p>
                    </DialogHeader>
                    {(() => {
                        // Read membership off the department, not subteamWorkers: that list
                        // belongs to whichever subteam is expanded, which need not be this one.
                        // Nobody-placed-yet first, since they are who a head is usually filling
                        // a subteam from, then grouped by their current subteam. `numeric`
                        // so age-group names run 2-3, 4-5 ... 10-11 rather than as text.
                        const byName = (a, b) =>
                            (a ?? '').localeCompare(b ?? '', undefined, { numeric: true })
                        const availableSubteamWorkers = (department?.workers ?? [])
                            .filter(w => w.subteam?.id !== selectedSubteam?.id)
                            .sort(
                                (a, b) =>
                                    Boolean(a.subteam) - Boolean(b.subteam) ||
                                    byName(a.subteam?.name, b.subteam?.name) ||
                                    byName(
                                        `${a.first_name} ${a.last_name}`,
                                        `${b.first_name} ${b.last_name}`
                                    )
                            )

                        if (availableSubteamWorkers.length === 0) {
                            return (
                                <p className="text-sm text-muted-foreground py-4 text-center">
                                    All department members are already assigned to this subteam.
                                </p>
                            )
                        }

                        return (
                            <div className="space-y-2 max-h-80 overflow-y-auto">
                                {availableSubteamWorkers.map(worker => {
                                    const isPending = pendingSubteamWorkerIds.includes(worker.id)
                                    return (
                                        <div
                                            key={worker.id}
                                            className={`flex items-center justify-between gap-3 p-3 border rounded-md transition-colors ${
                                                isPending
                                                    ? 'border-primary bg-primary/5'
                                                    : 'hover:bg-accent'
                                            }`}
                                        >
                                            <div className="min-w-0">
                                                <p className="text-sm font-medium">
                                                    {worker.first_name} {worker.last_name}
                                                </p>
                                                <p className="truncate text-xs text-muted-foreground">
                                                    {worker.email}
                                                </p>
                                            </div>
                                            <div className="flex shrink-0 items-center gap-2">
                                                {/* Gold, because adding them is a move rather than
                                                    an addition and the head should see it coming.
                                                    Not destructive — it is reversible and routine. */}
                                                {worker.subteam ? (
                                                    <Badge variant="warning">
                                                        In {worker.subteam.name}
                                                    </Badge>
                                                ) : (
                                                    <Badge variant="secondary">No subteam</Badge>
                                                )}
                                                <Button
                                                    size="sm"
                                                    variant={isPending ? 'outline' : 'default'}
                                                    disabled={submittingSubteamMembers}
                                                    onClick={() =>
                                                        togglePendingSubteamWorker(worker.id)
                                                    }
                                                >
                                                    {isPending
                                                        ? 'Remove'
                                                        : worker.subteam
                                                          ? 'Move'
                                                          : 'Add'}
                                                </Button>
                                            </div>
                                        </div>
                                    )
                                })}
                            </div>
                        )
                    })()}
                    <DialogFooter>
                        <Button
                            variant="outline"
                            disabled={submittingSubteamMembers}
                            onClick={() => handleAddSubteamMemberOpenChange(false)}
                        >
                            Cancel
                        </Button>
                        <Button
                            disabled={
                                pendingSubteamWorkerIds.length === 0 || submittingSubteamMembers
                            }
                            onClick={handleSubmitSubteamMembers}
                        >
                            {submittingSubteamMembers
                                ? 'Adding...'
                                : pendingSubteamWorkerIds.length === 0
                                  ? 'Add members'
                                  : `Add ${pendingSubteamWorkerIds.length} ${
                                        pendingSubteamWorkerIds.length === 1 ? 'member' : 'members'
                                    }`}
                        </Button>
                    </DialogFooter>
                </DialogContent>
            </Dialog>

            {/* Create / Edit subteam dialog */}
            <Dialog open={subteamDialogOpen} onOpenChange={setSubteamDialogOpen}>
                <DialogContent className="sm:max-w-md">
                    <DialogHeader>
                        <DialogTitle>{editingSubteam ? 'Edit Subteam' : 'Add Subteam'}</DialogTitle>
                    </DialogHeader>
                    <SubteamForm
                        initial={editingSubteam ?? undefined}
                        departmentDefaults={{
                            min: department?.min_workers_per_slot,
                            max: department?.max_workers_per_slot,
                        }}
                        roles={roles}
                        onSubmit={handleSubteamSubmit}
                        onCancel={() => {
                            setSubteamDialogOpen(false)
                            setEditingSubteam(null)
                        }}
                    />
                </DialogContent>
            </Dialog>

            {/* Create / Edit role dialog */}
            <Dialog open={roleDialogOpen} onOpenChange={setRoleDialogOpen}>
                <DialogContent className="sm:max-w-md">
                    <DialogHeader>
                        <DialogTitle>{editingRole ? 'Edit Role' : 'Add Role'}</DialogTitle>
                    </DialogHeader>
                    <RoleForm
                        initial={editingRole ?? undefined}
                        onSubmit={handleRoleSubmit}
                        onCancel={() => {
                            setRoleDialogOpen(false)
                            setEditingRole(null)
                        }}
                    />
                </DialogContent>
            </Dialog>
        </div>
    )
}
