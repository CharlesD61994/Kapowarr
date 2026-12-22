// Finding, uploading and reviewing TPB covers. The series page passes in the
// few things this needs; the review state lives here.
function createTPBCovers({base, apiKey, node, button, run, notify, message, shelf, books, cardEntry}) {
	let coverSession = null;
	let coverBatch = null;

	async function coverLookup(book, isbn = '') {
		coverSession = {id: book.id, isbn: isbn || book.isbn || '', loading: true, result: null, error: ''};
		await shelf();
		try {
			const response = await sendAPI('POST', base + '/' + book.id + '/cover', apiKey, {},
				isbn ? {isbn} : {});
			const {result} = await response.json();
			coverSession.result = result;
		} catch (error) {
			const body = error instanceof Response ? await error.json().catch(() => null) : null;
			coverSession.error = body?.error || error.message || 'Cover search failed. Try an ISBN.';
		}
		coverSession.loading = false;
		await shelf();
		if (coverSession.result?.candidates?.length === 0) {
			message.textContent = 'No exact cover match. Enter an ISBN or keep the existing cover.';
		}
	}

	async function uploadCover(book, file) {
		if (file.size > 20 * 1024 * 1024) throw Error('This image is too large (20 MB maximum).');
		const image = await new Promise((resolve, reject) => {
			const reader = new FileReader();
			reader.onload = () => resolve(reader.result.split(',')[1]);
			reader.onerror = () => reject(Error('Could not read this image.'));
			reader.readAsDataURL(file);
		});
		const session = coverSession;
		try {
			const response = await sendAPI('POST', base + '/' + book.id + '/cover', apiKey, {}, {image});
			const {result} = await response.json();
			session.result = result;
			session.error = '';
		} catch (error) {
			const body = error instanceof Response ? await error.json().catch(() => null) : null;
			throw Error(body?.error || error.message || 'Could not upload this image.');
		}
		await shelf();
	}

	async function nextCover() {
		coverSession = null;
		if (coverBatch) {
			while (coverBatch.ids.length) {
				const id = coverBatch.ids.shift();
				coverBatch.index++;
				const book = books().find(b => b.id === id);
				if (book && !book.cover && !['queued', 'running'].includes(book.job?.status)) {
					await coverLookup(book);
					cardEntry(id)?.querySelector('.tpb-cover-review')?.scrollIntoView({block: 'center'});
					return;
				}
			}
			coverBatch = null;
			notify('Cover review complete.');
		}
		await shelf();
	}

	function renderCoverReview(book) {
		const panel = node('div', '');
		panel.className = 'tpb-cover-review';
		const session = coverSession;
		if (session?.id !== book.id) return panel;
		if (coverBatch) panel.append(node('h3', 'Cover review ' + coverBatch.index + ' / ' + coverBatch.total));
		if (session.loading) {
			panel.append(node('p', 'Searching official editions and covers…'));
			return panel;
		}
		const results = session.result?.candidates || (session.result?.jpeg ? [session.result] : []);
		if (session.error || !results.length)
			panel.append(node('p', session.error || 'No confirmed paperback cover found. Enter the ISBN to search again.'));
		for (const result of results) {
			const candidate = node('article', '');
			const picture = node('img', '');
			picture.className = 'tpb-cover';
			picture.alt = 'Candidate cover for ISBN ' + result.isbn;
			picture.src = 'data:image/jpeg;base64,' + result.jpeg;
			const provider = result.source === 'upload' ? 'Your image' :
				result.source.includes('penguinrandomhouse') || result.source.includes('prhcomics') ?
				'Publisher' : 'Open Library';
			if (result.title) candidate.append(node('strong', result.title));
			candidate.append(picture, node('p', result.width + ' × ' + result.height +
				' · ' + result.quality + (result.isbn ? ' · ISBN ' + result.isbn : '') + ' · ' + provider),
				button('Use this cover', () => run(async () => {
					const response = await sendAPI('PUT', base + '/' + book.id + '/cover', apiKey, {},
						{revision: result.revision, sha256: result.sha256, isbn: result.isbn});
					const {result: saved} = await response.json();
					if (saved.queued) message.textContent = 'Updating the assembled CBZ.';
					await nextCover();
				})));
			panel.append(candidate);
		}
		if (session.result?.notices?.length) {
			const details = node('details', '');
			details.append(node('summary', 'Search details'));
			session.result.notices.forEach(note => details.append(node('p', note)));
			panel.append(details);
		}
		const fields = node('div', '');
		fields.className = 'tpb-fields';
		const label = node('label', 'ISBN (optional)');
		const input = node('input', '');
		input.value = session.isbn;
		input.maxLength = 40;
		input.inputMode = 'text';
		input.oninput = () => { if (coverSession === session) session.isbn = input.value; };
		label.append(input);
		fields.append(label, button('Find by ISBN', () => run(async () => {
			if (!input.value.trim()) throw Error('Enter an ISBN first.');
			await coverLookup(book, input.value.trim());
		})));
		panel.append(fields);
		const controls = node('div', '');
		controls.className = 'tpb-row';
		const picker = node('input', '');
		picker.type = 'file';
		picker.accept = 'image/jpeg,image/png,image/webp';
		picker.hidden = true;
		picker.onchange = () => {
			const file = picker.files[0];
			if (file) run(() => uploadCover(book, file));
		};
		controls.append(button('Upload cover', () => picker.click()), picker);
		controls.append(button('Keep existing cover', () => run(nextCover)));
		if (coverBatch) controls.append(button('Stop cover review', () => run(async () => {
			coverSession = coverBatch = null;
			await shelf();
		})));
		panel.append(controls);
		return panel;
	}

    function key(book) {
        if (coverSession?.id !== book.id) return '';
        return JSON.stringify([coverSession.loading, coverSession.error,
            coverSession.result?.candidates?.map(c => c.sha256), coverSession.result?.sha256,
            coverSession.result?.notices, coverBatch?.index, coverBatch?.total]);
    }

	return {
		render: renderCoverReview,
		key,
		isOpen: id => coverSession?.id === id,
		find(book) {
			coverBatch = null;
			return coverLookup(book);
		},
		reviewAll(ids) {
			coverBatch = {ids, index: 0, total: ids.length};
			return nextCover();
		}
	};
}
