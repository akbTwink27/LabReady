export interface UploadType {
	id: string;
	label: string;
	extensions: string[];
	required: boolean;
}

export interface UploadPolicy {
	maxFiles: number;
	maxFileBytes: number;
	types: UploadType[];
}

interface Criterion {
	id: string;
	title: string;
	description: string;
}

export interface Assignment {
	id: string;
	title: string;
	source: string;
	variants: { id: string; title: string }[];
	criteriaVersions: { id: string; title: string; variants: Record<string, Criterion[]> }[];
}

export interface Catalog {
	assignments: Assignment[];
	upload: UploadPolicy;
	fixturesEnabled: boolean;
}

export const VERDICT_LABELS = {
	ready: 'Готово',
	revise: 'Доработать',
	manual_review: 'Нужна ручная проверка'
} as const;

export const FIXTURES = { ...VERDICT_LABELS, error: 'Техническая ошибка' } as const;

type Verdict = keyof typeof VERDICT_LABELS;
export type Scenario = keyof typeof FIXTURES;

interface RunRequest {
	assignmentId: string;
	criteriaVersionId: string;
	variantId: string;
	files: File[];
	idempotencyKey: string;
	scenario: Scenario;
}

interface RunResult {
	runId: string;
	submissionId: string;
	verdict: Verdict;
	message: string;
}

export async function fetchCatalog(signal: AbortSignal): Promise<Catalog> {
	const response = await fetch('/api/labs/assignments', { signal });
	if (!response.ok) throw new Error('Не удалось загрузить список лабораторных. Повторите попытку.');
	return response.json();
}

export async function submitRun(request: RunRequest, signal: AbortSignal): Promise<RunResult> {
	const body = new FormData();
	const fileKeys = request.files.map((_, index) => `file-${index + 1}`);
	body.append(
		'manifest',
		JSON.stringify({
			assignmentId: request.assignmentId,
			criteriaVersionId: request.criteriaVersionId,
			submissions: [{ variantId: request.variantId, fileKeys }]
		})
	);
	request.files.forEach((file, index) => body.append(fileKeys[index], file));

	const response = await fetch('/api/labs/runs', {
		method: 'POST',
		headers: {
			'Idempotency-Key': request.idempotencyKey,
			'X-LabReady-Test-Scenario': request.scenario
		},
		body,
		signal
	});
	if (!response.ok) {
		const error = await response.json().catch(() => null);
		const detail = typeof error?.detail === 'string' ? error.detail : '';
		throw new Error(detail || 'Не удалось отправить работу. Повторите попытку.');
	}

	return response.json();
}
