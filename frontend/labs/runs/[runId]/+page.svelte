<script lang="ts">
	import * as Alert from '@ggml-org/llama-ui/ui/alert';
	import { Button } from '@ggml-org/llama-ui/ui/button';
	import { goto } from '#lib/utils/navigation.ts';
	import { page } from '$app/state';
	import { tick } from 'svelte';
	import LabsHeader from '../../LabsHeader.svelte';
	import {
		fetchRun,
		isActive,
		processed,
		STATUS_LABELS,
		submissionName,
		submissionStage,
		VERDICT_LABELS,
		type RunDetails,
		type SubmissionSummary
	} from '../../labs-api';
	import { labsParams, runHref, submissionHref } from '../../labs-navigation';
	import { createPoller } from '../../polling.svelte';

	const filters = {
		all: 'Все сдачи',
		revise: 'Доработать',
		manual_review: 'Нужна ручная проверка',
		ready: 'Готово',
		failed: 'Ошибки обработки',
		active: 'В процессе'
	};
	type Filter = keyof typeof filters;
	const poller = createPoller<RunDetails>();
	const viewedRunId = $derived(page.params.runId);
	const params = $derived(labsParams(page.url));
	const filter = $derived.by<Filter>(() => {
		const value = params.get('filter');
		return value && Object.hasOwn(filters, value) ? (value as Filter) : 'all';
	});
	const rows = $derived(
		poller.data?.submissions.filter((submission) => matches(submission, filter)) ?? []
	);
	let restoredRow: string | null = null;

	function matches(submission: SubmissionSummary, filter: Filter): boolean {
		switch (filter) {
			case 'all':
				return true;
			case 'active':
				return isActive(submission.status);
			case 'failed':
				return submission.status === 'failed';
			default:
				return submission.verdict === filter;
		}
	}

	$effect(() => {
		const runId = viewedRunId;
		if (!runId) return;
		poller.start(
			(signal) => fetchRun(runId, signal),
			(run) => processed(run.counts) < run.counts.total,
			(run) => {
				const only = run.submissions[0];
				if (
					run.submissions.length === 1 &&
					only.status === 'completed' &&
					!labsParams(page.url).get('overview')
				) {
					void goto(submissionHref(runId, only.submissionId), { replace: true });
				}
			}
		);
		return poller.stop;
	});

	$effect(() => {
		const row = params.get('row');
		if (!row) {
			restoredRow = null;
			return;
		}
		if (row === restoredRow || !rows.some(({ submissionId }) => submissionId === row)) return;
		restoredRow = row;
		void tick().then(() =>
			document.getElementById(`submission-${row}`)?.scrollIntoView({ block: 'nearest' })
		);
	});

	function selectFilter(event: Event) {
		const next = (event.currentTarget as HTMLSelectElement).value;
		const runId = viewedRunId;
		if (runId)
			void goto(runHref(runId, { filter: next, overview: params.get('overview') || undefined }), {
				replace: true,
				reset: false
			});
	}
</script>

<main
	lang="ru"
	class="mx-auto flex w-full max-w-5xl min-w-0 flex-col gap-5 px-4 pb-16 pt-(--page-top) md:px-8 md:pt-8"
>
	<LabsHeader title={poller.data?.assignmentTitle || 'Ход проверки'} />
	{#if poller.error}
		<Alert.Root>
			<Alert.Title>{poller.error}</Alert.Title>
			{#if poller.updatedAt}<Alert.Description
					>Последние данные на {poller.updatedAt.toLocaleTimeString('ru-RU')}.</Alert.Description
				>{/if}
		</Alert.Root>
	{/if}
	{#if poller.loading}
		<p class="text-body-sm text-muted-foreground" role="status">Загружаем состояние проверки…</p>
	{/if}
	{#if poller.data}
		{@const run = poller.data}
		{@const current = run.submissions.find((submission) => submission.status === 'running')}
		<section
			class="flex flex-col gap-2 rounded-xl border border-border p-3 sm:p-4"
			aria-labelledby="labs-progress"
		>
			<h2 id="labs-progress" class="text-label">Ход проверки</h2>
			{#if run.workingDirectory}
				<p class="text-body-sm wrap-anywhere">Папка отчётов · {run.workingDirectory}</p>
			{/if}
			{#if run.submissions.some((item) => item.reportError)}
				<p class="text-body-sm text-destructive">Не все отчёты записаны на диск. Подробности в карточках работ.</p>
			{/if}
			<p class="text-body-sm" aria-live="polite">
				Обработано {processed(run.counts)} из {run.counts.total}. Завершено {run.counts.completed}.
				Ошибок {run.counts.failed}.
			</p>
			<progress
				class="w-full accent-primary"
				aria-label="Обработано сдач"
				value={processed(run.counts)}
				max={run.counts.total}
			></progress>
			{#if current}<p class="text-body-sm text-muted-foreground">
					{submissionName(current)} · {submissionStage(current)}
				</p>{/if}
		</section>
		{#if run.submissions.length > 1}
			<label class="flex flex-wrap items-center gap-2 text-label">
				Фильтр
				<select
					class="max-w-full rounded-md border border-border bg-background px-2 py-1 text-body-sm"
					onchange={selectFilter}
					value={filter}
				>
					{#each Object.entries(filters) as [id, label] (id)}<option value={id}>{label}</option
						>{/each}
				</select>
			</label>
		{/if}
		{#if !rows.length}
			<p class="text-body-sm text-muted-foreground">По выбранному фильтру сдач нет.</p>
		{:else}
			<div class="overflow-hidden rounded-xl border border-border" role="table" aria-label="Сдачи">
				<div
					class="hidden gap-4 bg-muted/40 p-3 text-caption font-medium md:grid md:grid-cols-[minmax(0,1.3fr)_minmax(0,1.2fr)_minmax(0,1.2fr)_auto]"
					role="row"
				>
					<div role="columnheader">Сдача</div>
					<div role="columnheader">Вариант и файлы</div>
					<div role="columnheader">Состояние</div>
					<div role="columnheader"><span class="sr-only">Действие</span></div>
				</div>
				{#each rows as row (row.submissionId)}
					<div
						id={`submission-${row.submissionId}`}
						class="grid min-w-0 gap-2 border-b border-border p-3 last:border-b-0 md:grid-cols-[minmax(0,1.3fr)_minmax(0,1.2fr)_minmax(0,1.2fr)_auto] md:gap-4"
						role="row"
					>
						<div class="text-label wrap-anywhere" role="cell">{submissionName(row)}</div>
						<div class="min-w-0 text-body-sm" role="cell">
							<p class="wrap-anywhere">{row.variantTitle || row.variantId}</p>
							<p class="text-caption text-muted-foreground wrap-anywhere">
								{row.files.map(({ fileName }) => fileName).join(', ')}
							</p>
						</div>
						<div class="text-body-sm" role="cell">
							<p>
								{STATUS_LABELS[row.status]}{#if row.verdict}
									· {VERDICT_LABELS[row.verdict]}{/if}
							</p>
							{#if row.error}<p class="text-caption text-destructive wrap-anywhere">
									{row.error.message}
								</p>{/if}
						</div>
						<div role="cell">
							<Button
								href={submissionHref(
									run.runId,
									row.submissionId,
									filter === 'all' ? undefined : filter
								)}
								size="sm"
								variant="outline"
							>
								{row.status === 'completed' ? 'Открыть результат' : 'Открыть сдачу'}
							</Button>
						</div>
					</div>
				{/each}
			</div>
		{/if}
	{/if}
</main>
