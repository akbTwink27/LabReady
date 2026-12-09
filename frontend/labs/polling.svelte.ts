import { LabsApiError } from './labs-api';

export function createPoller<T>() {
	let data = $state.raw<T>();
	let error = $state('');
	let missing = $state(false);
	let updatedAt = $state<Date>();
	let loading = $state(true);
	let timer: ReturnType<typeof setTimeout> | undefined;
	let controller: AbortController | undefined;
	let read: ((context: AbortSignal) => Promise<T>) | undefined;
	let active: (data: T) => boolean;
	let onData: ((data: T) => void) | undefined;

	function stop() {
		clearTimeout(timer);
		controller?.abort();
	}

	async function poll() {
		const load = read;
		if (!load) return;
		const request = new AbortController();
		controller = request;
		let next = true;
		try {
			const response = await load(request.signal);
			if (request.signal.aborted) return;
			data = response;
			error = '';
			missing = false;
			updatedAt = new Date();
			next = active(response);
			onData?.(response);
		} catch (reason) {
			if (request.signal.aborted) return;
			missing = reason instanceof LabsApiError && reason.status === 404;
			error = missing ? 'Проверка или сдача не найдена.' : 'Нет связи с сервером.';
			next = !missing;
		} finally {
			if (!request.signal.aborted) {
				loading = false;
				if (next) timer = setTimeout(poll, 2000);
			}
		}
	}

	function start(loader: typeof read, needsPolling: typeof active, afterRead?: typeof onData) {
		stop();
		read = loader;
		active = needsPolling;
		onData = afterRead;
		data = undefined;
		error = '';
		missing = false;
		updatedAt = undefined;
		loading = true;
		void poll();
	}

	function refresh() {
		stop();
		void poll();
	}

	return {
		get data() {
			return data;
		},
		get error() {
			return error;
		},
		get updatedAt() {
			return updatedAt;
		},
		get loading() {
			return loading;
		},
		start,
		stop,
		refresh
	};
}
