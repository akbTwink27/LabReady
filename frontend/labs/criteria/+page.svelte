<script lang="ts">
	import { Button } from '@ggml-org/llama-ui/ui/button';
	import { Input } from '@ggml-org/llama-ui/ui/input';
	import { Label } from '@ggml-org/llama-ui/ui/label';
	import { Textarea } from '@ggml-org/llama-ui/ui/textarea';
	import { ArrowLeft, Plus, Trash2 } from '@lucide/svelte';
	import { onMount } from 'svelte';

	type Material = 'report' | 'sql';

	interface Criterion {
		id: string;
		title: string;
		description: string;
		reference: string;
		required: boolean;
		expected: string;
		accepted: string[];
		scale: Record<string, string>;
		passingScore: number;
		materials: Material[];
	}

	interface Variant {
		title: string;
		criteria: Criterion[];
	}

	interface Rubric {
		id: string;
		title: string;
		assignmentId: string;
		assignmentTitle: string;
		verdictRule: 'required-v1';
		variants: Record<string, Variant>;
		approved: boolean;
	}

	interface Draft {
		id: string;
		revision: number;
		fileName: string;
		excerpts: { text: string; line: number | null; page: number | null; section: string | null }[];
		warnings: string[];
		rubric: Rubric;
		published: Rubric | null;
	}

	interface DraftLink {
		id: string;
		title: string;
		published: boolean;
	}

	const base = '/api/labs';
	const scores = ['1', '2', '3', '4', '5'];
	const materialOptions = [
		{ id: 'report', label: 'Отчёт' },
		{ id: 'sql', label: 'SQL-код' }
	] as const;
	const editorClass =
		'w-full rounded-md border border-border bg-background px-3 py-2 text-body-sm focus-visible:outline-ring';
	let assignments = $state<{ id: string; title: string }[]>([]);
	let draftLinks = $state<DraftLink[]>([]);
	let assignmentId = $state('');
	let draft = $state<Draft>();
	let manual = $state<File>();
	let variantId = $state('');
	let criterionId = $state('');
	let busy = $state(false);
	let error = $state('');
	let notice = $state('');
	let conflict = $state(false);
	let activeRequest: AbortController | undefined;

	const variants = $derived(Object.entries(draft?.rubric.variants ?? {}));
	const criteria = $derived(draft?.rubric.variants[variantId]?.criteria ?? []);
	const criterion = $derived(criteria.find((item) => item.id === criterionId));
	const readOnly = $derived(!draft || !!draft.published || busy);

	async function request<T>(path: string, signal: AbortSignal, init?: RequestInit): Promise<T> {
		const response = await fetch(base + path, { ...init, signal });
		if (response.ok) return response.json();
		const data = await response.json().catch(() => null);
		if (response.status === 409) conflict = true;
		throw new Error(
			typeof data?.detail === 'string'
				? data.detail
				: Array.isArray(data?.detail) && data.detail.length
					? 'Проверьте поля и шкалу критериев. У каждого варианта должен быть обязательный критерий.'
					: 'Не удалось выполнить запрос. Повторите попытку.'
		);
	}

	async function perform(action: (signal: AbortSignal) => Promise<void>) {
		if (busy) return;
		const controller = new AbortController();
		activeRequest = controller;
		busy = true;
		error = '';
		notice = '';
		conflict = false;
		try {
			await action(controller.signal);
		} catch (reason) {
			if (!controller.signal.aborted) {
				error =
					reason instanceof TypeError
						? 'Связь с сервером прервалась.'
						: String((reason as Error).message);
			}
		} finally {
			busy = false;
		}
	}

	onMount(() => {
		void perform(async (signal) => {
			assignments = (await request<{ assignments: typeof assignments }>('/assignments', signal))
				.assignments;
			if (assignments.length) {
				assignmentId = assignments[0].id;
				await refreshList(signal);
			}
		});
		return () => activeRequest?.abort();
	});

	async function refreshList(signal: AbortSignal) {
		const data = await request<{ drafts: DraftLink[] }>(
			`/assignments/${assignmentId}/drafts`,
			signal
		);
		draftLinks = data.drafts;
	}

	function setDraft(loaded: Draft) {
		draft = loaded;
		if (!Object.hasOwn(loaded.rubric.variants, variantId))
			variantId = Object.keys(loaded.rubric.variants)[0];
		const available = loaded.rubric.variants[variantId].criteria;
		if (!available.some((item) => item.id === criterionId)) criterionId = available[0]?.id ?? '';
	}

	function openDraft(id: string) {
		void perform(async (signal) => {
			setDraft(await request<Draft>(`/drafts/${id}`, signal));
		});
	}

	function createDraft(event: SubmitEvent) {
		event.preventDefault();
		const file = manual;
		if (!assignmentId || !file) return;
		void perform(async (signal) => {
			const body = new FormData();
			body.append('manual', file);
			setDraft(
				await request<Draft>(`/assignments/${assignmentId}/drafts`, signal, {
					method: 'POST',
					body
				})
			);
			await refreshList(signal);
			notice = 'Черновик создан. Проверьте критерии по методичке.';
		});
	}

	function jsonBody(method: string, data: unknown): RequestInit {
		return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) };
	}

	async function persistDraft(current: Draft, signal: AbortSignal) {
		const rubric = $state.snapshot(current.rubric);
		for (const variant of Object.values(rubric.variants)) {
			for (const item of variant.criteria) {
				item.accepted = item.accepted.map((entry) => entry.trim()).filter(Boolean);
			}
		}
		const saved = await request<Draft>(
			`/drafts/${current.id}`, signal, jsonBody('PUT', { revision: current.revision, rubric })
		);
		setDraft(saved);
		return saved;
	}

	function saveDraft(approve: boolean) {
		const current = draft;
		if (!current || current.published) return;
		void perform(async (signal) => {
			let saved = await persistDraft(current, signal);
			if (approve) {
				saved = await request<Draft>(
					`/drafts/${current.id}/approve`,
					signal,
					jsonBody('POST', { revision: saved.revision })
				);
				setDraft(saved);
				notice = `Утверждена версия ${saved.published?.id}.`;
			} else {
				notice = 'Черновик сохранён.';
			}
			await refreshList(signal);
		});
	}

	function requestSuggestions() {
		const current = draft;
		if (!current || current.published) return;
		void perform(async (signal) => {
			const saved = await persistDraft(current, signal);
			const originalCount = saved.rubric.variants[variantId].criteria.length;
			const suggested = await request<Draft>(
				`/drafts/${current.id}/suggest`, signal, jsonBody('POST', { revision: saved.revision, variantId })
			);
			setDraft(suggested);
			const updated = suggested.rubric.variants[variantId].criteria;
			if (updated.length > originalCount) {
				criterionId = updated[originalCount].id;
				notice = 'Предложения добавлены в черновик. Сверьте их с методичкой.';
			} else {
				notice = 'Модель предложила критерии, которые уже есть в варианте.';
			}
		});
	}

	function addCriterion() {
		const list = draft?.rubric.variants[variantId]?.criteria;
		if (!list) return;
		const id = `criterion-${crypto.randomUUID().slice(0, 8)}`;
		list.push({
			id,
			title: '',
			description: '',
			reference: '',
			required: true,
			expected: '',
			accepted: [''],
			scale: { '1': '', '2': '', '3': '', '4': '', '5': '' },
			passingScore: 4,
			materials: ['report']
		});
		criterionId = id;
	}

	function removeCriterion() {
		const variant = draft?.rubric.variants[variantId];
		if (!variant || variant.criteria.length < 2) return;
		variant.criteria = variant.criteria.filter((item) => item.id !== criterionId);
		criterionId = variant.criteria[0].id;
	}
</script>

<svelte:head><title>Критерии · LabReady</title></svelte:head>

<main
	lang="ru"
	class="mx-auto flex w-full max-w-7xl flex-col gap-6 px-4 pb-16 pt-(--page-top) md:px-8 md:pt-8"
>
	<header class="flex flex-wrap items-center justify-between gap-3">
		<h1 class="text-heading tracking-tight">Критерии</h1>
		<Button href="#/labs" variant="ghost"><ArrowLeft class="size-4" /> К проверкам</Button>
	</header>

	<form
		class="flex flex-wrap items-end gap-3 rounded-xl border border-border p-4"
		onsubmit={createDraft}
	>
		<div class="min-w-0 flex-1 basis-52">
			<Label for="criteria-assignment">Лабораторная</Label>
			<select
				id="criteria-assignment"
				class={editorClass}
				value={assignmentId}
				disabled={busy}
				onchange={(event) => {
					assignmentId = event.currentTarget.value;
					draft = undefined;
					void perform(refreshList);
				}}
			>
				{#each assignments as assignment (assignment.id)}
					<option value={assignment.id}>{assignment.title}</option>
				{/each}
			</select>
		</div>
		<div class="min-w-0 flex-1 basis-60">
			<Label for="criteria-manual">Методичка</Label>
			<Input
				id="criteria-manual"
				type="file"
				accept=".pdf,.docx,.txt"
				disabled={busy}
				onchange={(event) => (manual = event.currentTarget.files?.[0])}
			/>
		</div>
		<Button disabled={busy || !manual || !assignmentId} type="submit">Создать черновик</Button>
	</form>

	{#if draftLinks.length}
		<div class="flex flex-wrap gap-2" aria-label="Сохранённые черновики">
			{#each draftLinks as entry (entry.id)}
				<Button
					disabled={busy}
					onclick={() => openDraft(entry.id)}
					variant={entry.id === draft?.id ? 'secondary' : 'outline'}
				>
					{entry.title}{entry.published ? ' · утверждено' : ''}
				</Button>
			{/each}
		</div>
	{/if}

	{#if error}
		<div
			class="flex flex-wrap items-center gap-3 rounded-lg border border-destructive/40 p-3"
			role="alert"
		>
			<p>{error}</p>
			{#if conflict && draft}
				<Button variant="outline" onclick={() => draft && openDraft(draft.id)}
					>Загрузить сохранённую версию</Button
				>
			{/if}
		</div>
	{/if}
	<p class="text-body-sm text-muted-foreground empty:hidden" role="status">{notice}</p>

	{#if draft}
		<div class="grid min-w-0 gap-5 lg:grid-cols-2">
			<section
				class="min-w-0 space-y-3 rounded-xl border border-border p-4"
				aria-labelledby="manual-title"
			>
				<h2 id="manual-title" class="text-label wrap-anywhere">{draft.fileName}</h2>
				{#each draft.warnings as warning}
					<p class="text-body-sm text-muted-foreground">{warning}</p>
				{/each}
				<div class="max-h-[65vh] space-y-3 overflow-y-auto">
					{#each draft.excerpts as excerpt}
						<div class="rounded-lg bg-muted/40 p-3">
							{#if excerpt.page || excerpt.line || excerpt.section}
								<p class="mb-1 text-caption text-muted-foreground">
									{excerpt.page
										? `Страница ${excerpt.page}`
										: excerpt.line
											? `Строка ${excerpt.line}`
											: excerpt.section}
								</p>
							{/if}
							<p class="text-body-sm wrap-anywhere whitespace-pre-wrap">{excerpt.text}</p>
						</div>
					{:else}
						<p class="text-body-sm text-muted-foreground">В методичке нет доступного текста.</p>
					{/each}
				</div>
			</section>

			<section
				class="min-w-0 space-y-4 rounded-xl border border-border p-4"
				aria-labelledby="rubric-title"
			>
				<h2 id="rubric-title" class="text-label">Набор критериев</h2>
				{#if draft.published}
					<p class="text-body-sm">Утверждённая версия {draft.published.id}</p>
				{/if}
				<Label for="criteria-version-title">Название версии</Label>
				<Input id="criteria-version-title" disabled={readOnly} bind:value={draft.rubric.title} />
				<div class="grid gap-3 sm:grid-cols-2">
					<div>
						<Label for="criteria-variant">Вариант</Label>
						<select
							id="criteria-variant"
							class={editorClass}
							value={variantId}
							onchange={(event) => {
								variantId = event.currentTarget.value;
								criterionId = draft?.rubric.variants[variantId].criteria[0]?.id ?? '';
							}}
						>
							{#each variants as [id, variant] (id)}
								<option value={id}>{variant.title}</option>
							{/each}
						</select>
					</div>
					<div>
						<Label for="criteria-item">Критерий</Label>
						<select id="criteria-item" class={editorClass} bind:value={criterionId}>
							{#each criteria as item (item.id)}
								<option value={item.id}>{item.title || 'Новый критерий'}</option>
							{/each}
						</select>
					</div>
				</div>
				{#if criterion}
					<div class="flex flex-wrap gap-2">
						<Button disabled={readOnly || criteria.length >= 30} onclick={requestSuggestions} variant="outline">
							Предложить критерии
						</Button>

						<Button
							disabled={readOnly || criteria.length >= 30}
							onclick={addCriterion}
							variant="outline"><Plus class="size-4" /> Добавить критерий</Button
						>
						<Button
							disabled={readOnly || criteria.length < 2}
							onclick={removeCriterion}
							variant="ghost"><Trash2 class="size-4" /> Удалить</Button
						>
					</div>
					<fieldset disabled={readOnly} class="min-w-0 space-y-3">
						<Label for="criterion-title">Название</Label>
						<Input id="criterion-title" bind:value={criterion.title} />
						<Label for="criterion-description">Требование</Label>
						<Textarea id="criterion-description" bind:value={criterion.description} />
						<Label for="criterion-reference">Пункт методички</Label>
						<Input id="criterion-reference" bind:value={criterion.reference} />
						<Label for="criterion-expected">Ожидаемый результат</Label>
						<Textarea id="criterion-expected" bind:value={criterion.expected} />
						<Label for="criterion-accepted">Допустимые решения, каждое с новой строки</Label>
						<Textarea
							id="criterion-accepted"
							value={criterion.accepted.join('\n')}
							oninput={(event) =>
								criterion && (criterion.accepted = event.currentTarget.value.split('\n'))}
						/>
						<label class="flex items-center gap-2 text-body-sm">
							<input type="checkbox" bind:checked={criterion.required} /> Обязательный критерий
						</label>
						<Label for="criterion-score">Проходной балл</Label>
						<select id="criterion-score" class={editorClass} bind:value={criterion.passingScore}>
							{#each scores as score (score)}
								<option value={Number(score)}>{score}</option>
							{/each}
						</select>
						{#each scores as score (score)}
							<div>
								<Label for={'criterion-score-' + score}>Описание балла {score}</Label>
								<Input id={'criterion-score-' + score} bind:value={criterion.scale[score]} />
							</div>
						{/each}
						<fieldset class="flex flex-wrap gap-3">
							<legend class="mb-2 text-label">Материалы</legend>
							{#each materialOptions as material (material.id)}
								<label class="flex items-center gap-2 text-body-sm">
									<input
										type="checkbox"
										checked={criterion.materials.includes(material.id)}
										onchange={(event) => {
											if (!criterion) return;
											criterion.materials = event.currentTarget.checked
												? [...criterion.materials, material.id]
												: criterion.materials.filter((item) => item !== material.id);
										}}
									/>
									{material.label}
								</label>
							{/each}
						</fieldset>
					</fieldset>
				{/if}
				<p class="text-body-sm text-muted-foreground">
					Нарушение обязательного критерия даёт вердикт «Доработать». При недостатке данных
					требуется ручная проверка. Если все обязательные критерии выполнены, работа готова.
				</p>
				{#if !draft.published}
					<div class="flex flex-wrap gap-2">
						<Button disabled={busy} onclick={() => saveDraft(false)} variant="outline"
							>Сохранить черновик</Button
						>
						<Button disabled={busy} onclick={() => saveDraft(true)}>Утвердить версию</Button>
					</div>
				{/if}
			</section>
		</div>
	{/if}
</main>
