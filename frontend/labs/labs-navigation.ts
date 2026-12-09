import { resolve } from '$app/paths';

function withParams(href: string, params: Record<string, string | undefined>): string {
	const query = new URLSearchParams();
	for (const [key, value] of Object.entries(params)) if (value) query.set(key, value);
	const suffix = query.toString();
	return suffix ? `${href}?${suffix}` : href;
}

export function labsParams(url: { hash: string; search: string }): URLSearchParams {
	const queryIndex = url.hash.indexOf('?');
	return new URLSearchParams(queryIndex === -1 ? url.search : url.hash.slice(queryIndex + 1));
}

export function runHref(
	runId: string,
	params: { filter?: string; row?: string; overview?: string } = {}
) {
	return withParams(resolve('/labs/runs/[runId]', { runId }), params);
}

export function submissionHref(runId: string, submissionId: string, filter?: string) {
	return withParams(
		resolve('/labs/runs/[runId]/submissions/[submissionId]', { runId, submissionId }),
		{ filter }
	);
}

export function newRunHref(
	params: { assignment?: string; variant?: string; version?: string; resume?: string } = {}
) {
	return withParams(resolve('/labs/new'), params);
}
