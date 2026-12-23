// The Boundaries editor: review, import and export how a series splits into
// TPBs. card() draws a preview and close() returns to the shelf.
function setupTPBMap({mapURL, apiKey, parent, el, node, button, run, card, form, close}) {
	// Pullbox tpbShelf importJSON/exportJSON, using the native API and DOM.
	const raw = el('raw');
	let confirmation;
	function resetMap() {
		confirmation = null;
		el('map-review').replaceChildren();
		el('map-submit').textContent = 'Preview boundaries';
	}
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
            try {
                await sendAPI('PUT', mapURL, apiKey, {}, {map, token: confirmation});
            } catch (error) {
                // A refused draft needs a new preview, not the same token again.
                resetMap();
                throw error;
            }
			el('map').hidden = true;
			return close();
		}
		const response = await sendAPI('POST', mapURL, apiKey, {}, map);
		const {result} = await response.json();
		showMap(map.books);
		const review = el('map-review');
		if (result.removed.length) review.append(node('p', 'Remove from shelf · ' + result.removed.join(', ')));
        for (const item of result.blocked) {
            const warning = node('p', item.title + ': ' + item.reason);
            warning.className = 'tpb-error';
            review.append(warning);
        }
        const changed = result.books.filter(book => book.change !== 'Keep' || book.notice);
		for (const book of changed) {
			review.append(node('strong', book.change + ' · ' + (book.confidence || 'manual')), card(book, true));
            if (book.notice) review.append(node('p', book.notice));
		}
        if (result.reordered) review.append(node('p', 'The order of the books changes.'));
        const unchanged = result.books.length - changed.length;
        if (unchanged) review.append(node('p', unchanged + ' unchanged'));
        // Keep the result and the buttons close to each other.
        el('map-edit').open = false;
        review.scrollIntoView({block: 'nearest'});
        if (result.blocked.length) return;
		confirmation = result.token;
		el('map-submit').textContent = 'Confirm ' + result.books.length + ' books';
	});
}
