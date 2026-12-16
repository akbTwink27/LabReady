<script lang="ts">
	import { onMount } from 'svelte';
	import { goto } from '#lib/utils/navigation.ts';
	import { Button } from '@ggml-org/llama-ui/ui/button';
	import * as Card from '@ggml-org/llama-ui/ui/card';
	import { FileText, FolderOpen, Upload, X } from '@lucide/svelte';
	import {
		choosePath, previewWorks, submitLocalRun, uploadManual,
		type Catalog, type LocalSubmission, type ManualVersion
	} from './labs-api';
	import { runHref } from './labs-navigation';

	let { assignment, maxSubmissions }: {
		assignment: NonNullable<Catalog['manualAssignment']>;
		maxSubmissions: number;
	} = $props();

	const folderKey = 'labready.windows.output';
	const controller = new AbortController();
	const signal = controller.signal;
	const dates = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'short', timeStyle: 'medium' });
	let folder = $state('');
	let manualPath = $state('');
	let sourcePath = $state('');
	let uploaded = $state<ManualVersion[]>([]);
	let manualId = $state('');
	let input = $state<HTMLInputElement>();
	let dragging = $state(false);
	let groups = $state<LocalSubmission[]>([]);
	let busy = $state('');
	let error = $state('');
	let lastRequest: { fingerprint: string; key: string } | undefined;
	const versions = $derived([...uploaded, ...assignment.manualVersions]);
	const selected = $derived(versions.find((m) => m.manualVersionId === manualId));
	const ready = $derived(selected && !busy && !manualPath.trim() && !sourcePath.trim()
		&& groups.length > 0 && groups.every((group) => group.variantId.trim()));

	onMount(() => {
		try {
			folder = localStorage.getItem(folderKey) ?? '';
		} catch { /* Browser storage is optional. */ }
		return () => controller.abort();
	});

	async function perform(message: string, action: () => Promise<void>) {
		if (busy) return;
		error = '';
		busy = message;
		try {
			await action();
		} catch (e) {
			if (!signal.aborted) error = e instanceof Error ? e.message : 'Не удалось выполнить операцию.';
		} finally {
			busy = '';
		}
	}

	function browse(target: 'output' | 'folder' | 'file') {
		void perform('Выберите путь в окне Windows…', async () => {
			const { path } = await choosePath(target === 'file' ? 'file' : 'folder', signal);
			if (!path) return;
			if (target === 'output') folder = path;
			else {
				sourcePath = path;
				await addWorks();
			}
		});
	}

	function loadManual(source: File | string) {
		manualId = '';
		void perform('Читаем методичку…', async () => {
			const version = await uploadManual(source, signal);
			uploaded = [version, ...uploaded];
			manualId = version.manualVersionId;
			manualPath = '';
		});
	}

	function dropManual(event: DragEvent) {
		event.preventDefault();
		dragging = false;
		if (busy) return;
		const files = event.dataTransfer?.files;
		if (files?.length === 1) loadManual(files[0]);
		else error = 'Перетащите один файл методички.';
	}

	async function addWorks() {
		const { submissions } = await previewWorks(sourcePath.trim(), signal);
		const known = new Set(groups.flatMap((group) => group.paths.map((path) => path.toLowerCase())));
		const incoming = submissions.filter((group) =>
			!group.paths.some((path) => known.has(path.toLowerCase()))
		);
		if (!incoming.length) throw new Error('Эти файлы уже добавлены. Очистите поле или укажите другой путь.');
		if (groups.length + incoming.length > maxSubmissions)
			throw new Error('В одном пакете можно проверить до ' + maxSubmissions + ' работ.');
		groups = [...groups, ...incoming];
		sourcePath = '';
		if (incoming.length !== submissions.length) error = 'Группы с повторяющимися файлами пропущены.';
	}

	function submit() {
		if (!ready) return;
		void perform('Проверяем файлы и размер контекста…', async () => {
			const fingerprint = JSON.stringify([manualId, folder, groups]);
			if (lastRequest?.fingerprint !== fingerprint)
				lastRequest = { fingerprint, key: crypto.randomUUID() };
			const accepted = await submitLocalRun(assignment, manualId, folder, groups, lastRequest.key, signal);
			try {
				localStorage.setItem(folderKey, folder.trim());
			} catch { /* The run is already saved on the server. */ }
			if (!signal.aborted) await goto(runHref(accepted.runId));
		});
	}
</script>

<Card.Root>
	<Card.Header>
		<Card.Title>Проверка по методичке</Card.Title>
		<Card.Description>Выберите файлы на компьютере, где запущен LabReady.</Card.Description>
	</Card.Header>
	<Card.Content>
		<fieldset disabled={!!busy} class="flex min-w-0 flex-col gap-6">
			<section class="grid min-w-0 gap-2">
				<label class="text-label" for="work-folder">Рабочая папка для отчётов</label>
				<div class="flex flex-wrap gap-2">
					<input id="work-folder" class="path" bind:value={folder} placeholder="D:\Лабораторные\Проверки" />
					<Button type="button" variant="outline" onclick={() => browse('output')}>
						<FolderOpen aria-hidden="true" />Обзор
					</Button>
				</div>
				<p class="text-caption text-muted-foreground">
					Для каждой методички создадим подпапку с TXT-отчётами. Если оставить поле пустым, используем папку LabReady по умолчанию.
				</p>
			</section>

			<section class="grid min-w-0 gap-3 border-t border-border pt-5">
				<h2 class="text-label">Методичка</h2>
				{#if versions.length}
					<select class="path" aria-label="Сохранённая методичка" bind:value={manualId}
						onchange={() => { manualPath = ''; error = ''; }}>
						<option value="">Выберите загруженную методичку</option>
						{#each versions as version (version.manualVersionId)}
							<option value={version.manualVersionId}>
								{version.fileName} · {dates.format(new Date(version.createdAt))} · {version.manualVersionId.slice(0, 6)}
							</option>
						{/each}
					</select>
				{/if}
				{#if selected}
					<p class="text-body-sm wrap-anywhere">Для всех работ выбрана методичка «{selected.fileName}».</p>
					{#each selected.warnings as warning}
						<p class="text-caption text-muted-foreground">{warning.message} {warning.page ? 'Стр. ' + warning.page : ''}</p>
					{/each}
					<Button type="button" variant="outline" onclick={() => (manualId = '')}>Загрузить другую</Button>
				{:else}
					<input hidden type="file" accept=".pdf,.docx,.txt" bind:this={input}
						onchange={(event) => {
							const file = event.currentTarget.files?.[0];
							if (file) loadManual(file);
							event.currentTarget.value = '';
						}} />
					<button type="button" class={['flex min-h-28 flex-col items-center justify-center gap-1 rounded-xl border border-dashed border-border px-3 py-4 hover:bg-accent', dragging && 'bg-accent ring-1 ring-primary']}
						onclick={() => input?.click()}
						ondragover={(e) => { e.preventDefault(); dragging = true; }}
						ondragleave={() => (dragging = false)} ondrop={dropManual}>
						<Upload class="mb-1 size-5" aria-hidden="true" />
						<span class="text-body-sm font-medium">Перетащите методичку сюда или выберите файл</span>
						<span class="text-caption text-muted-foreground">PDF, DOCX или TXT до 10 МиБ</span>
					</button>
					<div class="flex flex-wrap gap-2">
						<input class="path" aria-label="Путь к методичке" bind:value={manualPath}
							placeholder="D:\Лабораторные\Методичка.pdf" />
						<Button type="button" variant="outline" disabled={!manualPath.trim()}
							onclick={() => loadManual(manualPath.trim())}>Загрузить по пути</Button>
					</div>
				{/if}
			</section>

			<section class="grid min-w-0 gap-3 border-t border-border pt-5">
				<label class="text-label" for="works-path">Варианты лабораторной работы</label>
				<p class="text-body-sm text-muted-foreground">
					Укажите файл или папку. Каждый файл в корне — отдельная работа. Файлы внутри одной подпапки проверяются вместе.
				</p>
				<div class="flex flex-wrap gap-2">
					<input id="works-path" class="path" bind:value={sourcePath} placeholder="D:\Лабораторные\Варианты" />
					<Button type="button" variant="outline" disabled={!sourcePath.trim()}
						onclick={() => perform('Читаем список работ…', addWorks)}>Добавить по пути</Button>
				</div>
				<div class="flex flex-wrap gap-2">
					<Button type="button" variant="outline" onclick={() => browse('folder')}>
						<FolderOpen aria-hidden="true" />Выбрать папку
					</Button>
					<Button type="button" variant="outline" onclick={() => browse('file')}>
						<FileText aria-hidden="true" />Выбрать файл
					</Button>
				</div>
				<p class="text-caption text-muted-foreground">До {maxSubmissions} работ · до 4 файлов по 10 МиБ на работу · {assignment.workExtensions.join(', ')}</p>
				{#if groups.length}
					<h3 class="text-label">Добавлено работ · {groups.length}</h3>
					<p class="text-body-sm text-muted-foreground">Сверьте варианты с методичкой и уберите лишние файлы.</p>
					<ul class="divide-y divide-border rounded-xl border border-border">
						{#each groups as group, i (group.paths[0])}
							<li class="grid min-w-0 gap-2 p-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,2fr)_auto] sm:items-center">
								<input class="path" maxlength="120" aria-label={'Вариант работы ' + (i + 1)}
									placeholder="Номер варианта" bind:value={group.variantId} />
								<div class="min-w-0">
									{#each group.paths as path, fileIndex}
										<div class="flex items-center gap-1">
											<p class="min-w-0 text-caption wrap-anywhere">{path}</p>
											{#if group.paths.length > 1}
												<Button type="button" variant="ghost" size="sm" aria-label={'Убрать файл ' + path}
													onclick={() => group.paths.splice(fileIndex, 1)}><X aria-hidden="true" /></Button>
											{/if}
										</div>
										{#if selected && path.split('\\').pop() === selected.fileName}
											<p class="text-caption text-destructive">Имя совпадает с методичкой. Проверьте состав работы.</p>
										{/if}
									{/each}
								</div>
								<Button type="button" variant="ghost" size="sm" aria-label={'Убрать работу ' + (i + 1)}
									onclick={() => groups.splice(i, 1)}><X aria-hidden="true" />Убрать</Button>
							</li>
						{/each}
					</ul>
				{/if}
			</section>
		</fieldset>
		<div class="mt-5 flex flex-col items-start gap-3 border-t border-border pt-4">
			{#if error}<p class="text-body-sm text-destructive wrap-anywhere" role="alert">{error}</p>{/if}
			{#if busy}<p class="text-body-sm" role="status">{busy}</p>
			{:else if sourcePath.trim()}<p class="text-caption">Добавьте работы по указанному пути или очистите поле.</p>{/if}
			<Button type="button" disabled={!ready} onclick={submit}>Начать проверку</Button>
		</div>
	</Card.Content>
</Card.Root>

<style>
	.path {
		min-width: 0;
		width: 100%;
		flex: 1 1 16rem;
		padding: 0.5rem 0.75rem;
		background-color: var(--background);
		border: 1px solid var(--border);
		border-radius: 0.5rem;
		font-size: 0.875rem;
	}
	.path:focus-visible {
		outline: 2px solid var(--primary);
		outline-offset: 2px;
	}
</style>
