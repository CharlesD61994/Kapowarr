// The Boundaries editor: review, import and export how a series splits into
// TPBs. card() draws a preview and close() returns to the shelf.
function setupTPBMap({mapURL, bookURL, apiKey, parent, el, node, button, run, card, form, close, notify}) {
	// Pullbox tpbShelf importJSON/exportJSON, using the native API and DOM.
	const raw = el('raw');
	function parseMap() {
        let data;
        try {
            data = JSON.parse(raw.value);
        } catch (error) {
            throw Error('The JSON is not valid: ' + error.message);
        }
		const list = Array.isArray(data) ? data : data?.books;
		if (!Array.isArray(list) || list.some(b => !b || typeof b !== 'object'))
			throw Error('Expected a list of books.');
		return list;
	}
	function showMap(list) {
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
        el('map-edit').open = true;
        form.hidden = el('add-lookup').hidden = true;
		el('actions').hidden = el('books').hidden = true;
		el('map').hidden = false;
		el('json').open = true;
		raw.value = text;
		raw.oninput();
		showMap(parseMap());
		el('isbn-results').replaceChildren();
		el('lookup-code').value = '';
		el('json').open = false;
	}
	el('boundaries').onclick = () => run(async () => {
		openMap(JSON.stringify((await fetchAPI(mapURL, apiKey)).result));
	});
	el('map-import').onclick = el('import').onclick = () => el('file').click();
	el('file').onchange = event => {
		const file = event.target.files[0];
		event.target.value = '';
		if (file) run(async () => {
			if (file.size > 4194304) throw Error('Map exceeds 4 MiB');
			openMap(await file.text());
		});
	};
	el('map-export').onclick = el('export').onclick = () => run(async () => {
		const data = (await fetchAPI(mapURL, apiKey)).result;
		const a = document.createElement('a');
		a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type: 'application/json'}));
		a.download = 'series-' + parent.id + '-tpbs.json';
		a.click();
		setTimeout(() => URL.revokeObjectURL(a.href), 1000);
	});
	raw.oninput = () => {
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
	// One popup: what changes, then save and optionally start the assembly.
	function confirmMap(result) {
		const dialog = node('dialog', '');
		dialog.id = 'tpb-map-confirm';
		const content = node('form', '');
		content.method = 'dialog';
		content.append(node('h3', 'Confirm boundaries'));
		if (result.removed.length) content.append(node('p', 'Remove from shelf · ' + result.removed.join(', ')));
		for (const item of result.blocked) {
			const warning = node('p', item.title + ': ' + item.reason);
			warning.className = 'tpb-error';
			content.append(warning);
		}
		const changed = result.books.filter(book => book.change !== 'Keep' || book.notice);
		for (const book of changed) {
			content.append(node('strong', book.change + ' · ' + (book.confidence || 'manual')), card(book, true));
			if (book.notice) content.append(node('p', book.notice));
		}
		if (result.reordered) content.append(node('p', 'The order of the books changes.'));
		const unchanged = result.books.length - changed.length;
		if (unchanged) content.append(node('p', unchanged + ' unchanged'));
		const ready = changed.filter(book => book.change !== 'Keep' && book.confidence !== 'estimated' &&
			!book.missing_extras && book.owned_count === book.issues.length).length;

		const actions = node('div', '');
		actions.className = 'tpb-row';
		const choice = (text, value, primary) => {
			const control = node('button', text);
			control.value = value;
			if (primary) control.className = 'tpb-primary';
			actions.append(control);
		};
		choice(result.blocked.length ? 'Close' : 'Cancel', '');
		if (!result.blocked.length) {
			if (ready) {
				content.append(node('p', 'Assembling builds ' + ready + (ready > 1 ? ' TPBs' : ' TPB') +
					' and removes the individual files each one replaces, after verification.'));
				choice('Save without assembling', 'save');
				choice('Confirm and assemble', 'assemble', true);
			} else choice('Confirm ' + result.books.length + ' books', 'save', true);
		}
		content.append(actions);
		dialog.append(content);
		el('panel').append(dialog);
		return new Promise(resolve => {
			dialog.addEventListener('close', () => {
				dialog.remove();
				resolve(dialog.returnValue);
			});
			dialog.showModal();
		});
	}

	el('map-submit').onclick = () => run(async () => {
		const map = {books: parseMap()};
		const response = await sendAPI('POST', mapURL, apiKey, {}, map);
		const {result} = await response.json();
		showMap(map.books);
		const choice = await confirmMap(result);
		if (!choice) return;
		const saved = await (await sendAPI('PUT', mapURL, apiKey, {}, {map, token: result.token})).json();
		el('map').hidden = true;
		const failures = [];
		let queued = 0;
		if (choice === 'assemble') {
			for (const id of saved.result.changed) {
				try {
					await sendAPI('POST', bookURL + '/' + id + '/assemble', apiKey);
					queued++;
				} catch (error) {
					const body = error instanceof Response ? await error.json().catch(() => null) : null;
					failures.push(body?.error || error.message || 'Assembly not started');
				}
			}
		}
		await close();
		if (choice === 'assemble') notify(queued + (queued > 1 ? ' TPBs' : ' TPB') + ' queued for assembly' +
			(failures.length ? ' · not started: ' + [...new Set(failures)].join(' · ') : ''));
	});
}
