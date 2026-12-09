import type { SubmissionInput } from './labs-api';
import type { Material } from './materials';

export interface DraftSubmission {
	id: string;
	label: string;
	variantId: string;
	materials: Material[];
}

interface FileSelection {
	name: string;
	size: number;
}

export interface PendingRun {
	key: string;
	assignmentId: string;
	criteriaVersionId: string;
	batch: boolean;
	submissions: { label?: string; variantId: string; selectedFiles: FileSelection[] }[];
}

const storageKey = 'labready.pending-run';
const fileNames = new Intl.Collator('ru', { numeric: true });

export function draft(label = '', variantId = '', files: File[] = []): DraftSubmission {
	return {
		id: crypto.randomUUID(),
		label,
		variantId,
		materials: files.map((file) => ({ id: crypto.randomUUID(), file }))
	};
}

export function asPendingRun(
	key: string,
	assignmentId: string,
	criteriaVersionId: string,
	batch: boolean,
	submissions: SubmissionInput[]
): PendingRun {
	return {
		key,
		assignmentId,
		criteriaVersionId,
		batch,
		submissions: submissions.map(({ label, variantId, files }) => ({
			label,
			variantId,
			selectedFiles: files
				.map(({ name, size }) => ({ name, size }))
				.sort((a, b) => fileNames.compare(a.name, b.name) || a.size - b.size)
		}))
	};
}

export function readPendingRun(): PendingRun | null {
	try {
		const value = JSON.parse(sessionStorage.getItem(storageKey) ?? 'null') as PendingRun | null;
		return value &&
			typeof value.key === 'string' &&
			Array.isArray(value.submissions) &&
			value.submissions.length
			? value
			: null;
	} catch {
		return null;
	}
}

export function writePendingRun(pending: PendingRun): void {
	try {
		sessionStorage.setItem(storageKey, JSON.stringify(pending));
	} catch {}
}

export function forgetPendingRun(key: string): void {
	try {
		if (readPendingRun()?.key === key) sessionStorage.removeItem(storageKey);
	} catch {}
}

export function groupFolders(files: File[]): DraftSubmission[] {
	const byFolder = new Map<string, File[]>();
	for (const file of files) {
		const parts = file.webkitRelativePath.split('/');
		const folder = parts.length > 2 ? parts[1] : parts[0];
		const label = folder || 'Импортированная сдача';
		const existing = byFolder.get(label);
		if (existing) existing.push(file);
		else byFolder.set(label, [file]);
	}
	return [...byFolder]
		.sort(([a], [b]) => fileNames.compare(a, b))
		.map(([label, files]) =>
			draft(
				label.slice(0, 120),
				'',
				files.sort((a, b) => fileNames.compare(a.webkitRelativePath, b.webkitRelativePath))
			)
		);
}
