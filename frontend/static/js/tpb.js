// Use Kapowarr's existing authenticated library, including unmonitored issues.
function setupTPBs(parent, apiKey) {
	const base = '/volumes/' + parent.id + '/tpbs';
	const el = name => document.getElementById('tpb-' + name);
	const [issues, books] = el('tabs').querySelectorAll('button');
	const form = el('form');
	const series = el('series');
	const issue = el('issue');
	const message = el('status');
	let current, selected, reviewed, editing;
	let pending = false;

	function node(tag, text) {
		const element = document.createElement(tag);
		element.textContent = text;
		return element;
	}

	function button(label, action) {
		const control = node('button', label);
		control.type = 'button';
		control.onclick = action;
		return control;
	}

	async function run(action) {
		if (pending) return;
		pending = true;
		el('map').disabled = form.querySelector('fieldset').disabled = true;
		el('panel').setAttribute('aria-busy', 'true');
		message.textContent = 'Loading…';
		try {
			await action();
		} catch (error) {
			const body = error instanceof Response ? await error.json().catch(() => null) : null;
			message.textContent = body?.error || error.message || 'Could not load TPB data. Please retry.';
		} finally {
			if (message.textContent === 'Loading…') message.textContent = '';
			el('map').disabled = form.querySelector('fieldset').disabled = false;
			el('panel').removeAttribute('aria-busy');
			pending = false;
		}
	}

	function label(item) {
		return item.series_name ? item.series_name + ' (' + (item.year || '–') + ') #' +
			item.number : 'ComicVine ' + item.comicvine_id;
	}

	function card(book, preview = false) {
		const entry = node('article', '');
		const heading = node('div', '');
		heading.className = 'tpb-row';
		heading.append(node('h3', (book.volume ? 'Vol. ' + book.volume + ' · ' : '') + book.title));
		if (!preview) heading.append(button('Edit', () => run(() => edit(book))));
		entry.append(heading);
		if (book.isbn) entry.append(node('p', 'ISBN ' + book.isbn));
		const progress = node('progress', '');
		progress.max = book.issues.length;
		progress.value = book.owned_count;
		progress.setAttribute('aria-label', 'Issues with local files');
		entry.append(progress, node('p', book.owned_count + ' / ' + progress.max +
			' with local files · Not assembled'));
		const list = node('ol', '');
		for (const item of book.issues) {
			const line = node('li', '');
			const state = item.file_ids.length ? 'Local' : item.owned ? 'Shared file' :
				!item.issue_id ? 'Outside library' : 'No file';
			line.append(node('span', label(item)), node('small',
				state + (item.acquisition === 'queued' ? ' · In queue' : '')));
			list.append(line);
		}
		entry.append(list);
		return entry;
	}

	async function shelf() {
		const {result} = await fetchAPI(base, apiKey);
		el('books').replaceChildren(...result.map(book => card(book)));
		if (!result.length) message.textContent = 'No TPBs yet. Add issues from any series in your library.';
	}

	function toggle(showBooks) {
		issues.setAttribute('aria-pressed', String(!showBooks));
		books.setAttribute('aria-pressed', String(showBooks));
		document.getElementById('volume-issues').hidden = showBooks;
		el('panel').hidden = !showBooks;
		if (showBooks && form.hidden && el('map').hidden) run(shelf);
	}

	function invalidate() {
		reviewed = null;
		el('review').replaceChildren();
		el('submit').textContent = 'Preview';
		el('submit').disabled = !selected.length;
	}

	function renderOrder() {
		invalidate();
		el('order').replaceChildren();
		selected.forEach((item, i) => {
			const row = node('li', '');
			row.append(node('span', (i + 1) + '. ' + label(item)));
			for (const [text, delta] of [['Up', -1], ['Down', 1], ['Remove', 0]]) {
				const control = button(text, () => {
					selected.splice(i, 1);
					if (delta) selected.splice(i + delta, 0, item);
					renderOrder();
				});
				control.disabled = !selected[i + delta];
				control.setAttribute('aria-label', text + ' ' + label(item));
				row.append(control);
			}
			el('order').append(row);
		});
	}

	async function loadIssues() {
		issue.replaceChildren();
		el('add').disabled = true;
		current = Number(series.value) === parent.id ? parent :
			(await fetchAPI('/volumes/' + series.value, apiKey)).result;
		for (const item of current.issues) {
			issue.add(new Option('#' + item.issue_number + ' ' + (item.title || ''), item.comicvine_id));
		}
		el('add').disabled = !issue.options.length;
	}

	async function edit(book) {
		const volumes = (await fetchAPI('/volumes', apiKey)).result;
		series.replaceChildren();
		for (const volume of volumes) {
			series.add(new Option(volume.title + ' (' + (volume.year || '–') + ')', volume.id));
		}
		series.value = parent.id;
		await loadIssues();
		editing = book;
		selected = book ? [...book.issues] : [];
		el('title').value = book?.title || '';
		el('volume').value = book?.volume || '';
		el('isbn').value = book?.isbn || '';
		renderOrder();
		form.hidden = false;
		el('actions').hidden = el('books').hidden = true;
		el('title').focus();
	}

	function close() {
		form.hidden = true;
		el('actions').hidden = el('books').hidden = false;
		return shelf();
	}

	// Pullbox tpbShelf importJSON/exportJSON, using the native API and DOM.
	const mapURL = base + '/boundaries';
	const raw = el('raw');
	let confirmation;
	function resetMap() {
		confirmation = null;
		el('map-review').replaceChildren();
		el('map-submit').textContent = 'Preview boundaries';
	}
	function parseMap() {
		const data = JSON.parse(raw.value);
		const list = Array.isArray(data) ? data : data?.books;
		if (!Array.isArray(list) || list.some(b => !b || typeof b !== 'object'))
			throw Error('Expected a list of books.');
		return list;
	}
	function showMap(list) {
		resetMap();
		raw.value = JSON.stringify({books: list}, null, 2);
		el('map-order').replaceChildren();
		list.forEach((book, i) => {
			const row = node('li', '');
			const extent = book.issue_range?.join('–') || (book.issues?.length || 0) + ' issues';
			row.append(node('span', (i + 1) + '. ' + book.title + ' · ' + extent));
			for (const [text, delta] of [['Up', -1], ['Down', 1], ['Remove', 0]]) {
				const control = button(text, () => {
					list.splice(i, 1);
					if (delta) list.splice(i + delta, 0, book);
					showMap(list);
				});
				control.disabled = !list[i + delta];
				row.append(control);
			}
			el('map-order').append(row);
		});
	}
	function openMap(text) {
		el('actions').hidden = el('books').hidden = true;
		el('map').hidden = false;
		el('json').open = true;
		raw.value = text;
		raw.oninput();
		showMap(parseMap());
		el('json').open = false;
	}
	el('boundaries').onclick = () => run(async () => {
		openMap(JSON.stringify((await fetchAPI(mapURL, apiKey)).result));
	});
	el('import').onclick = () => el('file').click();
	el('file').onchange = event => {
		const file = event.target.files[0];
		event.target.value = '';
		if (file) run(async () => {
			if (file.size > 4194304) throw Error('Map exceeds 4 MiB');
			openMap(await file.text());
		});
	};
	el('export').onclick = () => run(async () => {
		const data = (await fetchAPI(mapURL, apiKey)).result;
		const a = document.createElement('a');
		a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type: 'application/json'}));
		a.download = 'series-' + parent.id + '-tpbs.json';
		a.click();
		setTimeout(() => URL.revokeObjectURL(a.href), 1000);
	});
	raw.oninput = () => {
		resetMap();
		el('map-order').replaceChildren();
	};
	el('parse').onclick = () => run(() => showMap(parseMap()));
	el('range').onsubmit = event => {
		event.preventDefault();
		const values = new FormData(event.target);
		run(() => {
			const list = parseMap();
			list.push({title: values.get('bookTitle'), volume: Number(values.get('volume')) || null,
				issue_range: [Number(values.get('first')), Number(values.get('last'))]});
			showMap(list);
			event.target.reset();
		});
	};
	el('map-cancel').onclick = () => run(() => {
		el('map').hidden = true;
		return close();
	});
	el('map-submit').onclick = () => run(async () => {
		const map = {books: parseMap()};
		if (confirmation) {
			await sendAPI('PUT', mapURL, apiKey, {}, {map, token: confirmation});
			el('map').hidden = true;
			return close();
		}
		const response = await sendAPI('POST', mapURL, apiKey, {}, map);
		const {result} = await response.json();
		showMap(map.books);
		const review = el('map-review');
		if (result.removed.length) review.append(node('p', 'Remove from shelf · ' + result.removed.join(', ')));
		for (const book of result.books) {
			review.append(node('strong', book.change + ' · ' + (book.confidence || 'manual')), card(book, true));
		}
		confirmation = result.token;
		el('map-submit').textContent = 'Confirm ' + result.books.length + ' books';
	});

	issues.onclick = () => toggle(false);
	books.onclick = () => toggle(true);
	el('new').onclick = () => run(() => edit(null));
	el('cancel').onclick = () => run(close);
	series.onchange = () => run(loadIssues);
	el('add').onclick = () => {
		const item = current.issues.find(i => i.comicvine_id === Number(issue.value));
		if (!item) return;
		if (selected.some(i => i.comicvine_id === item.comicvine_id)) {
			message.textContent = 'This issue is already in the book.';
			return;
		}
		message.textContent = '';
		selected.push({comicvine_id: item.comicvine_id, series_name: current.title,
			year: current.year, number: item.issue_number});
		renderOrder();
	};
	form.oninput = invalidate;
	form.onsubmit = event => {
		event.preventDefault();
		run(async () => {
			if (!reviewed) {
				const data = {
					title: el('title').value, volume: Number(el('volume').value) || null,
					isbn: el('isbn').value, issues: selected.map(i => ({comicvine_id: i.comicvine_id}))
				};
				const response = await sendAPI('POST', base + '/preview', apiKey, {}, data);
				const {result} = await response.json();
				el('review').replaceChildren(card(result, true));
				reviewed = data;
				el('submit').textContent = 'Save TPB';
				return;
			}
			if (editing) {
				await sendAPI('PUT', base + '/' + editing.id, apiKey, {},
					{...reviewed, revision: editing.revision});
			} else {
				await sendAPI('POST', base, apiKey, {}, reviewed);
			}
			await close();
		});
	};
}
