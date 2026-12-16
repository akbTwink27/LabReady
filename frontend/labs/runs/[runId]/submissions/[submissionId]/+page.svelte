<script lang="ts">
	import * as Alert from '@ggml-org/llama-ui/ui/alert';
	import { Button } from '@ggml-org/llama-ui/ui/button';
	import * as Card from '@ggml-org/llama-ui/ui/card';
	import { CircleCheck, CircleHelp, CircleX } from '@lucide/svelte';
	import { page } from '$app/state';
	import LabsHeader from '../../../../LabsHeader.svelte';
	import {
		CRITERION_LABELS,
		fetchSubmission,
		isActive,
		retrySubmission,
		STATUS_LABELS,
		submissionName,
		submissionStage,
		VERDICT_LABELS,
		type Evidence,
		type SubmissionDetails
	} from '../../../../labs-api';
	import { labsParams, newRunHref, runHref } from '../../../../labs-navigation';
	import { createPoller } from '../../../../polling.svelte';

	const poller = createPoller<SubmissionDetails>();
	const params = $derived(labsParams(page.url));
	const detail = $derived(poller.data);
	const criteria = $derived(detail?.criteria ?? []);
	const passed = $derived(criteria.filter((criterion) => criterion.status === 'passed').length);
	const orderedCriteria = $derived(
		[...criteria].sort((a, b) => Number(a.status === 'passed') - Number(b.status === 'passed'))
	);
	let retryKey: { submissionId: string; attempt: number; value: string } | undefined;
	let retryController: AbortController | undefined;
	let retryError = $state('');
	let retrying = $state(false);

	$effect(() => {
		const { runId, submissionId } = page.params;
		if (!runId || !submissionId) return;
		retryError = '';
		retrying = false;
		poller.start(
			(signal) => fetchSubmission(runId, submissionId, signal),
			(submission) => isActive(submission.status)
		);
		return () => {
			retryController?.abort();
			poller.stop();
		};
	});

	async function retry() {
		const { runId, submissionId } = page.params;
		if (!runId || !submissionId || !detail?.error?.retryable || retrying) return;
		const attempt = detail.attempt;
		if (retryKey?.attempt !== attempt || retryKey.submissionId !== submissionId) {
			retryKey = { submissionId, attempt, value: crypto.randomUUID() };
		}
		retryError = '';
		retrying = true;
		const controller = new AbortController();
		retryController = controller;
		try {
			await retrySubmission(runId, submissionId, retryKey.value, controller.signal);
		} catch (error) {
			if (!controller.signal.aborted) {
				retryError = error instanceof Error ? error.message : 'Не удалось повторить проверку.';
			}
		} finally {
			if (!controller.signal.aborted) {
				retrying = false;
				poller.refresh();
			}
		}
	}

	function sourceLocation(evidence: Evidence): string {
		const location = [
			evidence.line && `строка ${evidence.line}`,
			evidence.page && `страница ${evidence.page}`,
			evidence.section
		]
			.filter(Boolean)
			.join(', ');
		return location ? `${evidence.fileName} · ${location}` : evidence.fileName;
	}
</script>

<main
	lang="ru"
	class="mx-auto flex w-full max-w-4xl min-w-0 flex-col gap-5 px-4 pb-16 pt-(--page-top) md:px-8 md:pt-8"
>
	<LabsHeader title={detail?.assignmentTitle || 'Результат проверки'}>
		{#snippet actions()}
			{#if page.params.runId}
				<Button
					href={runHref(page.params.runId, {
						filter: params.get('filter') ?? undefined,
						row: page.params.submissionId,
						overview: '1'
					})}
					size="sm"
					variant="outline">К ходу проверки</Button
				>
			{/if}
		{/snippet}
	</LabsHeader>
	{#if poller.error}
		<Alert.Root>
			<Alert.Title>{poller.error}</Alert.Title>
			{#if poller.updatedAt}<Alert.Description
					>Последние данные на {poller.updatedAt.toLocaleTimeString('ru-RU')}.</Alert.Description
				>{/if}
		</Alert.Root>
	{/if}
	{#if poller.loading}
		<p class="text-body-sm text-muted-foreground" role="status">Загружаем сдачу…</p>
	{/if}
	{#if detail}
		<Card.Root>
			<Card.Header>
				<Card.Title
					>{detail.verdict
						? VERDICT_LABELS[detail.verdict]
						: STATUS_LABELS[detail.status]}</Card.Title
				>
				<Card.Description
					>{submissionName(detail)} · {detail.variantTitle || detail.variantId}</Card.Description
				>
			</Card.Header>
			<Card.Content class="flex min-w-0 flex-col gap-3">
				{#if detail.status === 'completed'}
					<p class="text-body-sm">Выполнено критериев: {passed} из {criteria.length}.</p>
					{#if detail.message}<p class="text-body-sm wrap-anywhere">{detail.message}</p>{/if}
					{#if detail.reportPath}
						<p class="text-body-sm wrap-anywhere">Файл проверки · {detail.reportPath}</p>
					{:else if detail.reportError}
						<p class="text-body-sm text-destructive">{detail.reportError}</p>
					{/if}
					<div>
						<Button
							href={newRunHref({
								assignment: detail.assignmentId,
								variant: detail.variantId,
								version: detail.criteriaVersionId
							})}
							variant="outline">Проверить исправленную работу</Button
						>
					</div>
				{:else if detail.error}
					<Alert.Root variant="destructive">
						<CircleX aria-hidden="true" />
						<Alert.Description>{detail.error.message}</Alert.Description>
					</Alert.Root>
					{#if detail.error.retryable}
						<div>
							<Button onclick={retry} disabled={retrying} variant="outline"
								>{retrying ? 'Запускаем повтор…' : 'Повторить после сбоя'}</Button
							>
						</div>
					{/if}
					{#if retryError}<p class="text-body-sm text-destructive" role="alert">
							{retryError}
						</p>{/if}
				{:else}
					<p class="text-body-sm" role="status">
						{submissionStage(detail)} · попытка {detail.attempt}
					</p>
				{/if}
				<p class="text-caption text-muted-foreground wrap-anywhere">
					Версия критериев {detail.criteriaVersionId}{#if detail.promptVersion}
						· {detail.model ? 'промпт' : 'версия проверки'} {detail.promptVersion}{/if}{#if detail.model}
						· модель {detail.model}{/if}
				</p>
			</Card.Content>
		</Card.Root>
		{#if detail.status === 'completed' && detail.extractionIssues?.length}
			<Alert.Root>
				<CircleHelp aria-hidden="true" />
				<Alert.Title>Замечания к чтению файлов</Alert.Title>
				<Alert.Description>
					<ul class="list-disc space-y-1 pl-4">
						{#each detail.extractionIssues as issue}
							<li class="wrap-anywhere">
								{issue.fileName}{#if issue.page}, страница {issue.page}{/if} · {issue.message}
							</li>
						{/each}
					</ul>
				</Alert.Description>
			</Alert.Root>
		{/if}
		{#if detail.status === 'completed'}
			<section aria-labelledby="labs-checklist" class="flex flex-col gap-3">
				<h2 id="labs-checklist" class="text-label">Чек-лист</h2>
				{#each orderedCriteria as criterion (criterion.id)}
					<details
						open={criterion.status !== 'passed'}
						class="min-w-0 rounded-xl border border-border p-3 sm:p-4"
					>
						<summary class="cursor-pointer text-label wrap-anywhere">
							<span class="inline-flex max-w-full items-start gap-2 align-middle">
								{#if criterion.status === 'passed'}
									<CircleCheck aria-hidden="true" class="size-4 shrink-0" />
								{:else if criterion.status === 'failed'}
									<CircleX aria-hidden="true" class="size-4 shrink-0 text-destructive" />
								{:else}
									<CircleHelp aria-hidden="true" class="size-4 shrink-0" />
								{/if}
								<span>{CRITERION_LABELS[criterion.status]} · {criterion.title}</span>
							</span>
						</summary>
						<div class="mt-3 flex min-w-0 flex-col gap-2 text-body-sm wrap-anywhere">
							{#if criterion.description}<p class="text-muted-foreground">
									{criterion.description}
								</p>{/if}
							{#if criterion.reference}<p class="text-caption text-muted-foreground">
									{criterion.reference}
								</p>{/if}
							{#if criterion.assessmentMethod === 'sql_structure'}
								<p class="text-caption text-muted-foreground">Разбор структуры SQL</p>
							{/if}
							<p>{criterion.explanation}</p>
							{#if criterion.recommendation}<p>
									<span class="font-medium">Что сделать</span> · {criterion.recommendation}
								</p>{/if}
							{#each criterion.manualReferences ?? (criterion.manualReference ? [criterion.manualReference] : []) as source}
								<blockquote class="border-l-2 border-primary pl-3">
									<p class="text-caption text-muted-foreground">Методичка · {sourceLocation(source)}</p>
									<p class="whitespace-pre-wrap">{source.excerpt}</p>
								</blockquote>
							{/each}
							{#each criterion.evidence as source}
								<details class="min-w-0 rounded-lg bg-muted/50 p-2.5">
									<summary class="cursor-pointer font-medium wrap-anywhere"
										>{sourceLocation(source)}</summary
									>
									<pre
										class="mt-2 overflow-auto text-caption whitespace-pre-wrap wrap-anywhere"><code
											>{source.excerpt}</code
										></pre>
								</details>
							{:else}
								<p class="text-caption text-muted-foreground">
									{criterion.evidenceReason || 'Подтверждённый фрагмент недоступен.'}
								</p>
							{/each}
						</div>
					</details>
				{/each}
			</section>
		{/if}
	{/if}
</main>
