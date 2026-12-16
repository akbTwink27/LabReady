export interface UploadType {
	id: string;
	label: string;
	extensions: string[];
	required: boolean;
}

export interface UploadPolicy {
	maxFiles: number;
	maxFileBytes: number;
	maxSubmissions?: number;
	maxRequestBytes?: number;
	types: UploadType[];
}

export interface Requirement {
	id: string;
	title: string;
	description: string;
	reference?: string;
	required?: boolean;
}

export interface Assignment {
	id: string;
	title: string;
	source: string;
	variants: { id: string; title: string }[];
	criteriaVersions: {
		id: string;
		title: string;
		approved?: boolean;
		variants: Record<string, Requirement[]>;
	}[];
}

export interface ManualVersion {
	manualVersionId: string;
	fileName: string;
	createdAt: string;
	warnings: { message: string; page?: number }[];
}

export interface LocalSubmission {
	variantId: string;
	paths: string[];
}

export interface Catalog {
	windowsPaths?: boolean;
	manualAssignment?: {
		id: string;
		criteriaVersionId: string;
		manualVersions: ManualVersion[];
		workExtensions: string[];
	};
	assignments: Assignment[];
	upload: UploadPolicy;
	fixturesEnabled: boolean;
	runsEnabled?: boolean;
}

export const VERDICT_LABELS = {
	ready: 'Готово',
	revise: 'Доработать',
	manual_review: 'Нужна ручная проверка'
} as const;

export const FIXTURES = { ...VERDICT_LABELS, error: 'Техническая ошибка' } as const;

export const STATUS_LABELS = {
	queued: 'В очереди',
	running: 'Проверяется',
	completed: 'Завершено',
	failed: 'Ошибка'
} as const;

export const CRITERION_LABELS = {
	passed: 'Выполнено',
	failed: 'Доработать',
	manual_review: 'Нужна ручная проверка'
} as const;

export type Verdict = keyof typeof VERDICT_LABELS;
export type Scenario = keyof typeof FIXTURES;
export type SubmissionStatus = keyof typeof STATUS_LABELS;

export interface SubmissionIssue {
	submissionIndex: number | null;
	fileKey: string | null;
	message: string;
}

export class LabsApiError extends Error {
	constructor(
		message: string,
		readonly status: number,
		readonly issues: SubmissionIssue[] = []
	) {
		super(message);
	}
}

export interface SubmissionInput {
	variantId: string;
	label?: string;
	files: File[];
}

export interface RunRequest {
	assignmentId: string;
	criteriaVersionId: string;
	submissions: SubmissionInput[];
	idempotencyKey: string;
}

export interface AcceptedRun {
	runId: string;
	submissions: { submissionId: string; index: number }[];
}

export interface FixtureResult {
	runId: string;
	submissionId: string;
	verdict: Verdict;
	message: string;
}

export interface RunCounts {
	total: number;
	queued: number;
	running: number;
	completed: number;
	failed: number;
}

export interface RunSummary {
	workingDirectory?: string;
	runId: string;
	assignmentId: string;
	assignmentTitle: string;
	criteriaVersionId: string;
	createdAt: string;
	counts: RunCounts;
}

interface SubmissionFile {
	fileId: string;
	fileName: string;
	sizeBytes: number;
	kind: string;
}

export interface SubmissionSummary {
	reportPath?: string;
	reportError?: string;
	submissionId: string;
	index: number;
	label: string | null;
	variantId: string;
	variantTitle: string;
	status: SubmissionStatus;
	stage: string;
	attempt: number;
	verdict: Verdict | null;
	error: { code: string; message: string; retryable: boolean } | null;
	files: SubmissionFile[];
}

export interface RunDetails extends RunSummary {
	submissions: SubmissionSummary[];
}

export interface Evidence {
	fileId: string;
	fileName: string;
	line?: number | null;
	page?: number | null;
	section?: string | null;
	excerpt: string;
}

export interface CriterionResult {
	manualReferences?: Evidence[];
	manualReference?: Evidence;
	assessmentMethod?: 'sql_structure';
	id: string;
	title: string;
	description?: string;
	reference?: string;
	required?: boolean;
	status: keyof typeof CRITERION_LABELS;
	explanation: string;
	recommendation?: string;
	evidence: Evidence[];
	evidenceReason?: string | null;
}

export interface SubmissionDetails extends SubmissionSummary {
	workingDirectory?: string;
	runId: string;
	assignmentId: string;
	assignmentTitle: string;
	criteriaVersionId: string;
	model?: string | null;
	promptVersion?: string | null;
	message?: string | null;
	criteria?: CriterionResult[] | null;
	extractionIssues?: {
		fileId: string;
		fileName: string;
		message: string;
		code: string;
		page?: number | null;
	}[];
}

export const processed = (counts: RunCounts) => counts.completed + counts.failed;
export const isActive = (status: SubmissionStatus) => status === 'queued' || status === 'running';

export function submissionName(submission: SubmissionSummary): string {
	return submission.label || `Сдача ${submission.index + 1}`;
}

export function submissionStage(submission: SubmissionSummary): string {
	if (submission.status !== 'running') return STATUS_LABELS[submission.status];
	if (submission.stage === 'extracting') return 'Читает файлы';
	if (submission.stage === 'grading') return 'Оценивает критерии';
	return STATUS_LABELS.running;
}

async function labsJson<T>(path: string, fallback: string, options: RequestInit): Promise<T> {
	const response = await fetch('/api/labs' + path, { cache: 'no-store', ...options });
	const data = await response.json().catch(() => null);
	if (!response.ok || data === null) {
		const detail = typeof data?.detail === 'string' ? data.detail : null;
		throw new LabsApiError(
			detail || fallback,
			response.status,
			Array.isArray(data?.issues) ? data.issues : []
		);
	}
	return data as T;
}

function localPost<T>(route: string, signal: AbortSignal, path?: string) {
	return labsJson<T>('/local/' + route, 'Не удалось прочитать путь Windows.', {
		method: 'POST',
		headers: { 'X-LabReady-Local': '1', 'Content-Type': 'application/json' },
		body: path ? JSON.stringify({ path }) : undefined,
		signal
	});
}

export const choosePath = (kind: 'file' | 'folder', signal: AbortSignal) =>
	localPost<{ path: string }>('choose?kind=' + kind, signal);

export const previewWorks = (path: string, signal: AbortSignal) =>
	localPost<{ submissions: LocalSubmission[] }>('preview', signal, path);

export function uploadManual(source: string | File, signal: AbortSignal) {
	if (typeof source === 'string') return localPost<ManualVersion>('manual', signal, source);
	const body = new FormData();
	body.append('manual', source);
	return labsJson<ManualVersion>('/assignments/manual/manuals', 'Не удалось загрузить методичку.', {
		method: 'POST', body, signal
	});
}

export function submitLocalRun(
	assignment: NonNullable<Catalog['manualAssignment']>,
	manualVersionId: string,
	workingDirectory: string,
	groups: LocalSubmission[],
	key: string,
	signal: AbortSignal
) {
	const localFiles: Record<string, string> = {};
	let next = 1;
	const submissions = groups.map(({ variantId, paths }) => ({
		variantId,
		fileKeys: paths.map((path) => {
			const name = 'file-' + next++;
			localFiles[name] = path;
			return name;
		})
	}));
	const body = new FormData();
	body.append('manifest', JSON.stringify({
		assignmentId: assignment.id, criteriaVersionId: assignment.criteriaVersionId,
		manualVersionId, workingDirectory: workingDirectory.trim() || undefined, submissions, localFiles
	}));
	return labsJson<AcceptedRun>('/runs', 'Не удалось принять работы.', {
		method: 'POST', body, signal,
		headers: { 'Idempotency-Key': key, 'X-LabReady-Local': '1' }
	});
}

export const fetchCatalog = (signal: AbortSignal) =>
	labsJson<Catalog>('/assignments', 'Не удалось загрузить список лабораторных.', { signal });

export const fetchRuns = async (signal: AbortSignal) =>
	(
		await labsJson<{ runs: RunSummary[] }>('/runs', 'Не удалось загрузить историю проверок.', {
			signal
		})
	).runs;

const runPath = (runId: string) => '/runs/' + encodeURIComponent(runId);
const submissionPath = (runId: string, submissionId: string) =>
	runPath(runId) + '/submissions/' + encodeURIComponent(submissionId);

export const fetchRun = (runId: string, signal: AbortSignal) =>
	labsJson<RunDetails>(runPath(runId), 'Не удалось загрузить проверку.', { signal });

export const fetchSubmission = (runId: string, submissionId: string, signal: AbortSignal) =>
	labsJson<SubmissionDetails>(submissionPath(runId, submissionId), 'Не удалось загрузить сдачу.', {
		signal
	});

export const retrySubmission = (
	runId: string,
	submissionId: string,
	key: string,
	signal: AbortSignal
) =>
	labsJson<{ runId: string; submissionId: string; attempt: number }>(
		submissionPath(runId, submissionId) + '/retry',
		'Не удалось повторить проверку.',
		{ method: 'POST', headers: { 'Idempotency-Key': key }, signal }
	);

function runBody(request: RunRequest): FormData {
	const body = new FormData();
	let nextKey = 1;
	const submissions = request.submissions.map(({ variantId, label, files }) => ({
		variantId,
		...(label ? { label } : {}),
		fileKeys: files.map((file) => {
			const key = `file-${nextKey++}`;
			body.append(key, file, file.name);
			return key;
		})
	}));
	body.append(
		'manifest',
		JSON.stringify({
			assignmentId: request.assignmentId,
			criteriaVersionId: request.criteriaVersionId,
			submissions
		})
	);
	return body;
}

export const submitRun = (request: RunRequest, signal: AbortSignal) =>
	labsJson<AcceptedRun>('/runs', 'Не удалось отправить работу. Повторите попытку.', {
		method: 'POST',
		headers: { 'Idempotency-Key': request.idempotencyKey },
		body: runBody(request),
		signal
	});

export const submitFixture = (request: RunRequest, scenario: Scenario, signal: AbortSignal) =>
	labsJson<FixtureResult>('/runs', 'Не удалось отправить тестовую работу.', {
		method: 'POST',
		headers: {
			'Idempotency-Key': request.idempotencyKey,
			'X-LabReady-Test-Scenario': scenario
		},
		body: runBody(request),
		signal
	});
