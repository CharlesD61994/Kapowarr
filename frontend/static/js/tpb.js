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
		form.querySelector('fieldset').disabled = true;
		el('panel').setAttribute('aria-busy', 'true');
		message.textContent = 'Loading…';
		try {
			await action();
		} catch (error) {
			const body = error instanceof Response ? await error.json().catch(() => null) : null;
			message.textContent = body?.error || 'Could not load TPB data. Please retry.';
		} finally {
			if (message.textContent === 'Loading…') message.textContent = '';
			form.querySelector('fieldset').disabled = false;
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
		if (showBooks && form.hidden) run(shelf);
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
