<script lang="ts">
	import { Button } from '@ggml-org/llama-ui/ui/button';
	import { APP_NAME, ROUTES } from '#lib/constants/index.ts';
	import { resolve } from '$app/paths';
</script>

<svelte:head>
	<title>Проверка лабораторных — {APP_NAME}</title>
</svelte:head>

<main
	lang="ru"
	class="mx-auto flex w-full max-w-7xl flex-col items-start gap-4 px-4 pt-(--page-top) md:px-8 md:pt-6"
>
	<h1 class="text-heading tracking-tight">Проверка лабораторных</h1>
	<p class="text-body-sm text-muted-foreground">Загрузка работ пока недоступна.</p>
	<Button href={resolve(ROUTES.START)} variant="outline">Вернуться в чат</Button>
</main>
