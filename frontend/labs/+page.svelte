<script lang="ts">
	import * as Alert from '@ggml-org/llama-ui/ui/alert';
	import { Button } from '@ggml-org/llama-ui/ui/button';
	import * as Card from '@ggml-org/llama-ui/ui/card';
	import { CircleX } from '@lucide/svelte';
	import { onMount } from 'svelte';
	import LabsHeader from './LabsHeader.svelte';
	import NewRun from './NewRun.svelte';
	import { readPendingRun, type PendingRun } from './drafts';
	import { fetchCatalog, fetchRuns, processed, type Catalog, type RunSummary } from './labs-api';
	import { newRunHref, runHref } from './labs-navigation';
	import { createPoller } from './polling.svelte';

	let catalog = $state<Catalog>();
	let pending = $state.raw<PendingRun | null>(null);
	let error = $state('');
	let catalogRequest: AbortController | undefined;
	const history = createPoller<RunSummary[]>();
	const formatDate = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'short' });

	async function loadCatalog() {
		catalogRequest?.abort();
		const request = new AbortController();
		catalogRequest = request;
		error = '';
		try {
			const data = await fetchCatalog(request.signal);
			if (request.signal.aborted) return;
			catalog = data;
			if (data.runsEnabled) {
				history.start(fetchRuns, (runs) =>
					runs.some((run) => processed(run.counts) < run.counts.total)
				);
			}
		} catch {
			if (!request.signal.aborted) error = 'Не удалось загрузить список лабораторных.';
		}
	}

	onMount(() => {
		pending = readPendingRun();
		void loadCatalog();
		return () => {
			catalogRequest?.abort();
			history.stop();
		};
	});
</script>

<main
	lang="ru"
	class="mx-auto flex w-full max-w-5xl flex-col gap-5 px-4 pb-16 pt-(--page-top) md:px-8 md:pt-8"
>
	<LabsHeader title="Проверка лабораторных" home>
		{#snippet actions()}
			{#if catalog?.runsEnabled && (history.data?.length || history.error)}
				<Button href={newRunHref()} size="sm">Новая проверка</Button>
			{/if}
		{/snippet}
	</LabsHeader>
	{#if error}
		<Alert.Root variant="destructive"
			><CircleX aria-hidden="true" /><Alert.Description>{error}</Alert.Description></Alert.Root
		>
		<div><Button onclick={loadCatalog} variant="outline">Загрузить снова</Button></div>
	{:else if !catalog}
		<p class="text-body-sm text-muted-foreground" role="status">Загружаем лабораторные работы…</p>
	{:else}
		{#if pending && catalog.runsEnabled}
			<Alert.Root>
				<Alert.Title>Есть незавершённая отправка</Alert.Title>
				<Alert.Description>
					Проверьте историю. Если запуск отсутствует, снова выберите файлы и повторите отправку с
					тем же ключом.
				</Alert.Description>
				<div>
					<Button href={newRunHref({ resume: '1' })} size="sm" variant="outline"
						>Восстановить отправку</Button
					>
				</div>
			</Alert.Root>
		{/if}
		{#if catalog.runsEnabled && history.error}
			<p class="text-body-sm text-muted-foreground" role="status">
				{history.error}{#if history.updatedAt}
					Данные на {history.updatedAt.toLocaleTimeString('ru-RU')}.{/if}
			</p>
		{/if}
		{#if !catalog.runsEnabled || (history.data && !history.data.length)}
			<NewRun {catalog} />
		{:else if history.loading}
			<p class="text-body-sm text-muted-foreground" role="status">Загружаем историю проверок…</p>
		{:else if history.data?.length}
			<section aria-labelledby="labs-history-title" class="flex flex-col gap-3">
				<h2 id="labs-history-title" class="text-label">История проверок</h2>
				<ul class="flex flex-col gap-3">
					{#each history.data as run (run.runId)}
						<li>
							<Card.Root>
								<Card.Content class="grid items-center gap-3 sm:grid-cols-[minmax(0,1fr)_auto]">
									<div class="min-w-0">
										<h3 class="text-label wrap-anywhere">{run.assignmentTitle}</h3>
										<p class="text-caption text-muted-foreground">
											{formatDate.format(new Date(run.createdAt))}
										</p>
										<p class="text-body-sm mt-2">
											Обработано {processed(run.counts)} из {run.counts.total}.
											{#if run.counts.failed}
												Ошибок {run.counts.failed}.
											{/if}
											{#if run.counts.running || run.counts.queued}
												Выполняется.
											{:else}
												Завершено.
											{/if}
										</p>
									</div>
									<div>
										<Button href={runHref(run.runId)} size="sm" variant="outline"
											>Открыть проверку</Button
										>
									</div>
								</Card.Content>
							</Card.Root>
						</li>
					{/each}
				</ul>
			</section>
		{:else}
			<div><Button onclick={history.refresh} variant="outline">Обновить список</Button></div>
		{/if}
	{/if}
</main>
