// Use Kapowarr's existing authenticated library, including unmonitored issues.
function fetchTPBShelf(volumeId, apiKey) {
	return Promise.all([
		fetchAPI('/volumes/' + volumeId + '/tpbs', apiKey),
		fetchAPI('/system/tasks', apiKey).catch(() => null)
	]);
}

function setupTPBs(parent, apiKey, initialShelf) {
	const base = '/volumes/' + parent.id + '/tpbs';
	const el = name => document.getElementById('tpb-' + name);
	const form = el('form');
	const series = el('series');
	const issue = el('issue');
	const message = el('status');
	let current, selected, reviewed, editing, addMetadata, addPreview, extraChoices;
	let pending = false;
	let shelfFailures = 0;
    let pendingIssuesInput;
    let readingItems = null, readingSignature = '';
    const placedCards = new Map();
	const expanded = new Set();
	const previouslyAssembled = new Set();
	let refreshOnRelease = false;
	let shelfBooks = [];
	let coverSession = null;
	let coverBatch = null;
	const mounted = new Map();
    const retireSessions = new Map();
    const pendingFinalizations = new Map();
    const finalizationNotices = new Map();
	let activeSearches = new Set();
	let shelfGeneration = 0;
	let refresh;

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

    let toastTimer;
    // The status line sits at the top of the panel, often off screen on a phone.
    function notify(text) {
        message.textContent = text;
        message.classList.add('tpb-toast');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => message.classList.remove('tpb-toast'), 8000);
    }

	async function run(action) {
		if (pending) return;
		pending = true;
		el('map').disabled = el('add-lookup').disabled = form.querySelector('fieldset').disabled = true;
		el('panel').setAttribute('aria-busy', 'true');
		
		try {
			await action();
		} catch (error) {
			const body = error instanceof Response ? await error.json().catch(() => null) : null;
			notify(body?.error || error.message || 'Could not load TPB data. Please retry.');

		} finally {
			el('map').disabled = el('add-lookup').disabled = form.querySelector('fieldset').disabled = false;
			el('panel').removeAttribute('aria-busy');
			pending = false;
			if (refreshOnRelease && form.hidden && el('map').hidden) {
				refreshOnRelease = false;
				scheduleShelf(0);
			}
		}
	}

	function label(item) {
		return item.series_name ? item.series_name + ' (' + (item.year || '–') + ') #' +
			item.number : 'ComicVine ' + item.comicvine_id;
	}

	function download(path, text) {
		const link = node('a', text);
		link.href = url_base + '/api' + base + path + '?api_key=' + encodeURIComponent(apiKey);
		link.download = '';
		link.className = 'tpb-download';
		return link;
	}

	// Keep all paths tied to the native issue identity, including crossover volumes.
	function searchables(book) {
		return book.confidence === 'estimated' ? [] : displayIssues(book).filter(item =>
			!item.owned && !item.upcoming && item.issue_id && item.volume_id && item.acquisition === 'none');
	}


    function displayIssues(book) {
        const items = book.issues.map(i => ({...i, tpbWatched: i.volume_id !== parent.id}));
        for (const r of book.extra_requirements || []) {
            if (r.item && items.some(i => i.comicvine_id === r.item.comicvine_id)) continue;
            items.push(r.item ? {...r.item, extra: true, tpbWatched: r.watchable} : {extra: true, extraLabel: r.label,
                owned: false, file_ids: [], shared_file_ids: [], verified_tpb_ids: [],
                series_name: r.series_name, number: r.number, year: r.year, matches: r.matches, tpbWatched: r.watchable});
        }
        return items;
    }

    async function findExtra(book, extraLabel, seriesCv) {
        notify('Searching for ' + extraLabel + '…');
        const response = await sendAPI('POST', base + '/' + book.id + '/resolve-extra', apiKey, {},
            seriesCv ? {label: extraLabel, series_cv: seriesCv} : {label: extraLabel});
        const {result} = await response.json();
        if (result.pending) {
            await shelf();
            notify(result.message || 'Not released / not yet listed. Kept as a required issue.');
            return;
        }
        if (result.choices) {
            const choices = result.choices;
            const names = choices.map((c, i) => (i + 1) + '. ' + c.series_name + ' (' + (c.year || 'unknown year') + ')');
            const answer = window.prompt('Confirm the exact series run for ' + extraLabel + ':\n' + names.join('\n'), '');
            if (answer === null) return;
            const index = Number(answer) - 1;
            if (!Number.isInteger(index) || !choices[index]) throw Error('Select a series from the list.');
            return findExtra(book, extraLabel, choices[index].series_cv);
        }
        const item = result.item;
        if (!item?.issue_id) throw Error('Issue could not be resolved.');
        expanded.add(book.id);
        await shelf();
        notify(item.owned ? 'Issue already owned · confirm the extra issues and reading order.' :
            'Issue found in ' + label(item) + ' · confirm the extra issues and reading order.');
        if (item.upcoming && !item.owned) {
            notify('Upcoming · ' + (item.release_date || '') + ' · monitored by TPB');
        } else if (!item.owned && item.acquisition === 'none') {
            const queued = await queueSearch(item);
            await shelf();
            notify((queued ? 'Issue search queued' : 'Issue search already in progress') +
                ' · confirm the extra issues and reading order.');
        }
    }

    const searchKey = item => item.volume_id + ':' + item.issue_id;
    const isSearching = item => activeSearches.has(searchKey(item));

    async function queueSearch(item) {
        const key = searchKey(item);
        if (isSearching(item) || item.owned || item.upcoming || item.acquisition !== 'none') return false;
        await sendAPI('POST', '/system/tasks', apiKey, {}, {
            cmd: 'auto_search_issue', volume_id: item.volume_id, issue_id: item.issue_id,
            explicit: true
        });
        activeSearches.add(key);
        return true;
    }

    async function searchIssue(item) {
        if (await queueSearch(item)) {
            notify('Issue search queued · ' + label(item));
        }
        await shelf();
    }

    async function searchMissing(book) {
        // Re-read the shelf and native queue before submitting anything.
        const {result: latest} = await fetchAPI(base, apiKey);
        const currentBook = latest.find(item => item.id === book.id);
        if (!currentBook) throw Error('TPB no longer exists. Refresh the series.');
        await refreshSearches();
        let queued = 0, failures = 0;
        for (const item of searchables(currentBook)) {
            try {
                if (await queueSearch(item)) queued++;
            } catch (error) { failures++; }
        }
        await shelf();
        notify(queued + ' issue search' + (queued === 1 ? '' : 'es') + ' queued' +
            (failures ? ' · ' + failures + ' could not be queued' : '') +
            (!queued && !failures ? ' · no eligible missing issues (already queued or unresolved)' : ''));
    }

	function titleIcon(control, file, name) {
		const image = node('img', '');
		image.alt = '';
		image.src = url_base + '/static/img/' + file;
		control.replaceChildren(image);
		control.setAttribute('aria-label', name);
		control.title = name;
		control.classList.add('tpb-icon', 'icon-text-color');
		return control;
	}

	function cardMenu(book, entries) {
		const menu = node('details', '');
		menu.className = 'tpb-menu';
		const toggle = node('summary', '⋯');
		toggle.setAttribute('aria-label', 'More actions for ' + book.title);
		toggle.title = 'More actions';
		const content = node('div', '');
		content.className = 'tpb-menu-content';
		for (const item of entries) {
			item.addEventListener('click', () => { menu.open = false; });
			content.append(item);
		}
		menu.append(toggle, content);
		return menu;
	}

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
				const book = shelfBooks.find(b => b.id === id);
				if (book && !book.cover && !['queued', 'running'].includes(book.job?.status)) {
					await coverLookup(book);
					mounted.get(id)?.entry.querySelector('.tpb-cover-review')?.scrollIntoView({block: 'center'});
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

	function card(book, preview = false) {
		const entry = node('article', '');
		entry.className = 'tpb-card';
		if (book.id) entry.dataset.bookId = book.id;
		const job = book.job;
		const busy = ['queued', 'running'].includes(job?.status);
		const build = book.build;
		const restored = build?.recovered.length === book.issues.length;
		const assembled = Boolean(build?.verified && !restored);
		if (!preview && assembled) {
			expanded.delete(book.id);
			previouslyAssembled.add(book.id);
		} else if (!preview && previouslyAssembled.has(book.id)) {
			previouslyAssembled.delete(book.id);
			if (restored) expanded.add(book.id);
		}

		const heading = node('div', '');
		heading.className = 'tpb-card-heading';
		if (!preview) {
			const cover = node('div', '');
			cover.className = 'tpb-cover-slot';
			const placeholder = node('span', 'No cover');
			placeholder.className = 'tpb-cover-placeholder';
			cover.append(placeholder);
			if (book.cover) {
				const image = node('img', '');
				image.className = 'tpb-thumbnail';
				image.alt = book.title + ' cover';
				image.loading = 'lazy';
				image.src = url_base + '/api' + base + '/' + book.id + '/cover?api_key=' +
					encodeURIComponent(apiKey) + '&revision=' + coverKey(book);
				placeholder.hidden = true;
				image.addEventListener('error', () => { image.hidden = true; placeholder.hidden = false; });
				cover.append(image);
			}
			heading.append(cover);
		}
		const info = node('div', '');
		info.className = 'tpb-card-info';
		info.append(node('h3', (book.volume ? 'TPB ' + book.volume + ' · ' : '') + book.title));
		const members = displayIssues(book);
        const hasExtras = Boolean(book.missing_extras);
        const showMembers = !assembled || hasExtras;
        const total = members.length;
        const owned = members.filter(item => item.owned).length;
        const otherSeries = members.some(item => item.extraLabel ?
            item.series_name?.toLowerCase() !== parent.title?.toLowerCase() || Number(item.year) !== Number(parent.year) :
            item.volume_id !== parent.id);
		const state = hasExtras ? (assembled ? 'Assembled · extra issues need review' : 'Confirm extra issues and reading order') : assembled ? (build.published === false ? 'Assembled · not in library' : 'Assembled') : restored ? 'Disassembled' : build && !build.verified ?
			(build.problem || 'Archive missing or changed') : book.confidence === 'estimated' ? 'Review boundaries' : owned === total ? 'Ready to assemble' :
			(total - owned) + ' issues missing';
		const numbers = members.map(item => String(item.number ?? ''));
		const consecutive = numbers.length && numbers.every((n, i) =>
			/^\d+$/.test(n) && Number(n) === Number(numbers[0]) + i);
		const extent = otherSeries ? 'Multi-series' : consecutive ?
			'Issues #' + numbers[0] + (total > 1 ? '–' + numbers[total - 1] : '') : total + ' issues';
		if (!preview) {
			const subtitle = node('p', extent);
			subtitle.className = 'tpb-subtitle';
			info.append(subtitle);
		}
		const ownership = node('div', '');
		ownership.className = 'tpb-ownership';
		const pill = node('span', hasExtras ? 'REVIEW' : assembled ? 'TPB' : busy ? 'WORKING' :
			owned === total ? 'OWNED' : 'MISSING');
		pill.className = 'tpb-badge ' + (hasExtras ? 'tpb-badge-neutral' : assembled || owned === total ? 'tpb-badge-good' :
			busy ? 'tpb-badge-neutral' : 'tpb-badge-missing');
		if (!preview) ownership.append(pill);
		ownership.append(node('span', (preview && otherSeries ? 'Multi-series · ' : '') +
			owned + ' / ' + total + ' owned'));
		info.append(ownership);
		const status = node('p', state);
		status.className = assembled ? 'tpb-complete' : 'tpb-state';
		info.append(status);
        if (assembled && build.retained) info.append(node('small',
            build.retained + ' original file(s) retained · finalize to verify duplicates'));
        else if (!preview && assembled && finalizationNotices.has(book.id)) {
            const notice = node('small', 'Finalized · no duplicate individual files remain');
            notice.setAttribute('role', 'status');
            info.append(notice);
        }
        if (book.missing_extras) {
            const extras = node('p', 'Review the extra issues below before assembling.');
            extras.className = 'tpb-error';
            info.append(extras);
        }
		if ((!assembled && owned !== total) || busy) {
			const progress = node('progress', '');
			progress.max = Math.max(1, busy ? job.total : total);
			progress.value = busy ? job.progress : owned;
			progress.setAttribute('aria-label', busy ? 'Assembly progress' : 'Owned issues');
			info.append(progress);
		}
		if (busy) {
            const jobState = node('p', job.action + ' · ' + job.status + ' · ' + job.progress + '/' + job.total);
            jobState.className = 'tpb-job-state';
            info.append(jobState);
        }
		if (job?.error && (!assembled || ['cover','publish','retire','assemble','disassemble','import'].includes(job.action))) {
			const error = node('p', job.error);
			error.className = 'tpb-error';
			info.append(error);
		}
		const checks = new Map((job?.checks || []).map(check => [check.comicvine_id, check]));
		if (checks.size && !assembled && !busy) info.append(node('small', 'Last check · ' +
			job.checks.filter(c => c.usable).length + ' / ' + book.issues.length + ' usable' + (hasExtras ? ' · confirmed members only' : '')));
		heading.append(info);
		entry.append(heading);

		const list = node('ol', '');
		list.className = 'tpb-collected';
		if (!preview && book.id) list.id = 'tpb-collected-' + book.id;
		if (preview || showMembers) {
			for (const item of members) {
				const line = node('li', '');
				const description = node('div', '');
				const source = item.extraLabel ? (item.tpbWatched ? 'Required · monitored · waiting for ComicVine' : 'Confirm the series year to monitor') : item.file_ids.length ? 'Owned' : item.verified_tpb_ids.length ? 'Owned in verified TPB' :
					item.shared_file_ids.length ? 'Owned · shared file' : item.upcoming ? 'Upcoming' : !item.issue_id ? 'Outside library' :
					item.acquisition === 'queued' ? 'In queue' : isSearching(item) ? 'Searching…' :
					item.tpbWatched ? 'Missing · monitored by TPB' : !item.monitored || !item.series_monitored ? 'Missing · Unmonitored' : 'Missing';
				const check = checks.get(item.comicvine_id);
				description.append(node('span', item.extraLabel || label(item)));
                if (item.title) description.append(node('small', item.title));
                if (item.release_date) description.append(node('small', (item.release_date_kind === 'store' ? 'Release: ' : 'Catalog date: ') + item.release_date));
                description.append(node('small', source + (item.upcoming && item.tpbWatched ? ' · monitored by TPB' : '') + (item.extra && !item.extraLabel ? ' · Confirm reading order' : '') + (check ? ' · ' + check.reason : '')));
				line.append(description);
                if (!preview && item.extraLabel && item.number)
                    line.append(titleIcon(button('', () => run(() => findExtra(book, item.extraLabel))),
                        'search.svg', 'Find issue ' + item.extraLabel));
                if (!preview && !item.owned && item.issue_id && item.volume_id) {
                    const searching = isSearching(item);
                    const control = titleIcon(button('', () => run(async () => {
                        control.disabled = true;
                        const image = control.querySelector('img');
                        image.src = url_base + '/static/img/loading.svg';
                        image.classList.add('spinning');
                        try { await searchIssue(item); }
                        finally {
                            if (control.isConnected && !isSearching(item)) {
                                control.disabled = false;
                                image.src = url_base + '/static/img/search.svg';
                                image.classList.remove('spinning');
                            }
                        }
                    })),
                        searching ? 'loading.svg' : 'search.svg', 'Search ' + label(item));
                    control.disabled = searching || item.upcoming || item.acquisition !== 'none';
                    if (searching) control.querySelector('img').classList.add('spinning');
                    line.append(control);
                    if (typeof showManualSearch === 'function' && !item.upcoming && item.acquisition === 'none') {
                        const manual = cardMenu({title: label(item)}, [
                            button('Manual search ' + label(item), () => showManualSearch(apiKey, item.issue_id, item.volume_id))
                        ]);
                        line.append(manual);
                    }
                }
				if (!preview && build?.recovered.includes(item.comicvine_id))
					line.append(download('/' + book.id + '/archive/' + item.comicvine_id, 'Download issue'));
				if (!preview && item.issue_id && item.volume_id === parent.id && typeof showIssueInfo === 'function')
					line.append(button('Details', () => showIssueInfo(item.issue_id, apiKey)));
				else if (!preview && item.volume_id && item.volume_id !== parent.id) {
					const link = node('a', 'Open series');
					link.href = url_base + '/volumes/' + item.volume_id;
					line.append(link);
				}
				list.append(line);
			}
		}
		if (!preview) {
			const actions = node('div', '');
			actions.className = 'tpb-card-actions';
			const secondary = [];
			const act = action => run(() => start('/' + book.id + '/' + action));
			if (!busy) {
				if (assembled) {
					const link = titleIcon(download('/' + book.id + '/archive', 'Download TPB'),
						'download.svg', 'Download TPB');
					actions.append(link);
					secondary.push(button('Disassemble', () => act('disassemble')));
                    if (build.published === false || build.needs_finalization || build.retained) {
                        const session = retireSessions.get(book.id);
                        const publish = button(session?.phase === 'loading' ? 'Checking files…' :
                            session?.phase === 'submitting' || session?.phase === 'queued' ? 'Finalizing…' :
                            build.published ? 'Finalize TPB' : 'Publish to library',
                            () => build.published && build.retained ? reviewRetained(book) : act('publish'));
                        publish.disabled = ['loading','submitting','queued'].includes(session?.phase);
                        publish.className = 'tpb-primary tpb-assemble';
                        info.append(publish);
                    }
				} else {
					const assemble = button(restored ? 'Assemble again' : build && !build.verified ? 'Repair archive' : 'Assemble', () => act('assemble'));
					assemble.className = 'tpb-primary tpb-assemble';
					assemble.disabled = hasExtras || owned !== total || book.confidence === 'estimated';
					if (!hasExtras && owned === total) info.append(assemble);
					secondary.push(button('Check sources', () => act('check')));
					if (!build || restored) {
                        secondary.push(button('Edit', () => run(() => edit(book))));
                        if (hasExtras) info.append(button('Review extra issues', () => run(() => edit(book))));
                    }
					if (owned !== total) {
						const eligible = searchables(book).length > 0;
                        const search = titleIcon(button('', () => {
                            if (eligible) return run(() => searchMissing(book));
                            // No eligible auto-search does not mean no manual search.
                            expanded.add(book.id);
                            const toggle = heading.querySelector('.tpb-chevron');
                            if (toggle?.getAttribute('aria-expanded') === 'false') {
                                expanded.delete(book.id);
                                toggle.click();
                            }
                            notify('Search missing issues individually below. No monitoring changes required.');
                        }), 'search.svg', eligible ? 'Search missing issues' : 'Review missing issues');
                        if (!eligible) {
                            search.title = 'Open the issues below to search individually, including unmonitored issues';
                        }
						actions.append(search);
					}
				}
			}
			if (!busy) {
				secondary.push(button('Find official cover', () => run(async () => {
					coverBatch = null;
					await coverLookup(book);
				})));
			}
			if (coverSession?.id === book.id) entry.append(renderCoverReview(book));
            if (retireSessions.has(book.id)) entry.append(renderRetireReview(book));

			if (secondary.length) actions.prepend(cardMenu(book, secondary));
			if (showMembers) {
				const toggle = button('', () => {
					if (expanded.has(book.id)) expanded.delete(book.id); else expanded.add(book.id);
					updateToggle();
				});
				toggle.className = 'tpb-chevron tpb-icon';
				toggle.setAttribute('aria-controls', list.id);
				function updateToggle() {
					const open = expanded.has(book.id);
					list.hidden = !open;
					toggle.setAttribute('aria-expanded', String(open));
					toggle.setAttribute('aria-label', (open ? 'Hide issues in ' : 'Show issues in ') + book.title);
				}
				updateToggle();
				actions.append(toggle);
			}
			heading.append(actions);
		}

		// A verified, still assembled book has no issue list or expand button.
		if (preview || showMembers) entry.append(list);
		return entry;
	}

    async function retireError(error) {
        const body = error instanceof Response ? await error.json().catch(() => null) : null;
        return body?.error || (error instanceof Response ? 'Server error (HTTP ' + error.status + ')' :
            error.message || 'Could not review retained files. Please retry.');
    }

    // Keep the review in the card. Mobile Safari can dismiss or delay native
    // dialogs after asynchronous requests, leaving the old button looking inert.
    function refreshRetireCard() {
        reconcile(shelfBooks, false);
    }

    async function reviewRetained(book) {
        const previous = retireSessions.get(book.id);
        if (['loading','submitting','queued'].includes(previous?.phase)) return;
        const session = {phase:'loading', version:0, files:[], selected:new Set(), error:''};
        retireSessions.set(book.id, session);
        refreshRetireCard();
        try {
            const {result: files} = await fetchAPI(base + '/' + book.id + '/retire', apiKey);
            if (!Array.isArray(files)) throw Error('Invalid file review response');
            session.files = files;
            session.selected = new Set(files.filter(f => f.status === 'identical' && f.token).map(f => f.file_id));
            session.phase = 'review';
        } catch (error) {
            session.phase = 'error';
            session.error = await retireError(error);
        }
        if (retireSessions.get(book.id) === session) {
            session.version++;
            refreshRetireCard();
        }
    }

    function renderRetireReview(book) {
        const panel = node('section', '');
        panel.className = 'tpb-retire-review';
        panel.setAttribute('aria-label', 'Finalize TPB review');
        const session = retireSessions.get(book.id);
        panel.append(node('h3', 'Finalize TPB · Review individual files'));
        const status = node('p', '');
        status.setAttribute('role','status');
        panel.append(status);
        const cancel = button('Cancel', () => {
            retireSessions.delete(book.id);
            refreshRetireCard();
        });
        if (session.phase === 'loading') {
            status.textContent = 'Verifying the assembled TPB and the individual copies. Large archives can take a minute…';
            const loading = node('progress','');
            loading.setAttribute('aria-label','Verifying archive');
            panel.append(loading,cancel);
            return panel;
        }
        if (session.phase === 'submitting' || session.phase === 'queued') {
            status.textContent = session.phase === 'queued' ? 'Removal queued · verifying selected files again…' :
                'Submitting confirmed files…';
            const progress = node('progress','');
            progress.setAttribute('aria-label','Finalizing TPB');
            panel.append(progress);
            if (session.phase === 'queued' && session.error) {
                const error = node('p',session.error);
                error.className = 'tpb-error';
                panel.append(error,button('Refresh status', () => shelf().catch(() => scheduleShelf(2500))));
            }
            return panel;
        }
        if (session.phase === 'error') {
            const error = node('p',session.error);
            error.className = 'tpb-error';
            panel.append(error,button('Try again', () => reviewRetained(book)),cancel);
            return panel;
        }
        status.textContent = session.files.length ?
            'The assembled TPB has been verified. Select only the individual copies you want to permanently remove.' :
            'No retained individual files were found.';
        const selectedCount = node('small','');
        const submit = button('Remove selected copies', () => submitRetained(book,session));
        submit.className = 'tpb-primary';
        function setCount() {
            const count = session.selected.size;
            selectedCount.textContent = count + ' selected';
            submit.disabled = count === 0;
        }
        for (const file of session.files) {
            const line = node('div','');
            line.className = 'tpb-retire-file';
            line.append(node('strong',file.label),node('small',file.filename));
            if (file.title) line.append(node('small',file.title));
            if (file.status === 'blocked' || !file.token) {
                const reason = node('p','Protected · ' + (file.reason || 'Cannot verify this file'));
                reason.className = 'tpb-error';
                line.append(reason);
                if (file.detail) line.append(node('small',file.detail));
            } else {
                const count = file.individual_pages == null ? 'Individual copy: not readable' :
                    'Individual copy: ' + file.individual_pages + ' pages';
                line.append(node('small',count + ' · Verified TPB: ' + file.tpb_pages + ' pages'));
                const warning = node('p',file.status === 'unverified' ?
                    'The individual copy could not be verified: ' + (file.detail || file.reason) +
                    '. Its contents are unknown. Disassembly will restore the TPB version only.' :
                    file.status === 'different' ?
                    'Pages differ. Disassembly will restore the TPB version only.' :
                    'Identical pages in the verified TPB.');
                if (file.status !== 'identical') warning.className = 'tpb-error';
                line.append(warning);
                const label = node('label','');
                label.className = 'tpb-retire-choice';
                const check = node('input','');
                check.type = 'checkbox';
                check.checked = session.selected.has(file.file_id);
                check.onchange = () => {
                    if (check.checked) session.selected.add(file.file_id);
                    else session.selected.delete(file.file_id);
                    setCount();
                };
                label.append(check,node('span', (file.status === 'unverified' ?
                    'I understand the unreadable copy may contain different pages; permanently delete ' :
                    'Permanently delete individual copy of ') + file.label));
                line.append(label);
            }
            panel.append(line);
        }
        if (session.error) {
            const error = node('p',session.error);
            error.className = 'tpb-error';
            panel.append(error);
        }
        const controls = node('div','');
        controls.className = 'tpb-row';
        controls.append(selectedCount,cancel,submit);
        panel.append(controls);
        setCount();
        return panel;
    }

    async function submitRetained(book, session) {
        if (retireSessions.get(book.id) !== session || session.phase !== 'review') return;
        const approvals = session.files.filter(f => f.token && f.status !== 'blocked' &&
            session.selected.has(f.file_id)).map(f => ({
                file_id:f.file_id,token:f.token,...(f.status === 'unverified' ? {allow_unverified:true} : {})
            }));
        if (!approvals.length) return;
        session.phase = 'submitting';
        session.version++;
        refreshRetireCard();
        try {
            await sendAPI('POST',base + '/' + book.id + '/retire',apiKey,{}, {approvals});
        } catch (error) {
            session.phase = 'review';
            session.error = await retireError(error);
            session.version++;
            refreshRetireCard();
            return;
        }
        pendingFinalizations.set(book.id, 'retire');
        session.phase = 'queued';
        session.version++;
        refreshRetireCard();
        try { await shelf(); }
        catch (error) {
            if (retireSessions.get(book.id) === session) {
                session.error = await retireError(error);
                session.version++;
                refreshRetireCard();
                scheduleShelf(2500);
            }
        }
    }

	async function start(path) {
		const response = await sendAPI('POST', base + path, apiKey);
        const {result} = await response.json();
        if (path.endsWith('/publish')) {
            for (const id of result.queued || []) pendingFinalizations.set(id, 'publish');
            message.textContent = 'Verifying TPB and retiring duplicate originals…';
        }
        await shelf();
        if (path === '/assemble') message.textContent = result.queued.length + ' TPBs queued' +
            (result.skipped?.length ? ' · ' + result.skipped.map(b => b.title + ': ' + b.reason).join(' · ') : '');
	}

    async function refreshSearches() {
        const {result: tasks} = await fetchAPI('/system/tasks', apiKey);
        activeSearches = new Set(tasks.filter(t => t.action === 'auto_search_issue')
            .map(t => t.volume_id + ':' + t.issue_id));
    }

    function coverKey(book) {
        // The immutable asset, not the book revision, identifies the thumbnail.
        return book.cover ? (book.cover.sha || book.revision) : '';
    }

    function reviewKey(book) {
        if (coverSession?.id !== book.id) return '';
        return JSON.stringify([coverSession.loading, coverSession.error,
            coverSession.result?.candidates?.map(c => c.sha256), coverSession.result?.sha256,
            coverSession.result?.notices, coverBatch?.index, coverBatch?.total]);
    }

    function clearFinalizationNotice(id) {
        clearTimeout(finalizationNotices.get(id));
        finalizationNotices.delete(id);
    }

    function updateFinalizationNotice(book) {
        const requested = pendingFinalizations.get(book.id);
        const job = book.job;
        if (requested && job?.action === requested && !['queued','running'].includes(job.status)) {
            pendingFinalizations.delete(book.id);
            if (job.status === 'done' && !job.error && book.build?.verified &&
                    book.build.published && !book.build.retained && !book.build.recovered.length) {
                clearFinalizationNotice(book.id);
                // A receipt for this explicit action, not a persistent job-history label.
                // Do not replay on visit/reload or on unattended jobs.
                finalizationNotices.set(book.id, setTimeout(() => {
                    finalizationNotices.delete(book.id);
                    reconcile(shelfBooks, false);
                }, 6000));
            }
        }
        if (finalizationNotices.has(book.id) && (!book.build?.verified ||
                !book.build.published || book.build.retained || book.build.recovered.length ||
                job?.error || ['queued','running'].includes(job?.status))) {
            clearFinalizationNotice(book.id);
        }
    }

    function reconcile(books, fromServer = true) {
        const container = el('books');
        const ids = new Set(books.map(b => b.id));
        for (const [id, saved] of mounted) {
            if (!ids.has(id)) {
                saved.entry.remove();
                mounted.delete(id);
                retireSessions.delete(id);
                pendingFinalizations.delete(id);
                clearFinalizationNotice(id);
            }
        }
        let position = [...container.children].find(e => !e.classList.contains('tpb-placed-issue')) || null;
        for (const book of books) {
            if (fromServer) updateFinalizationNotice(book);
            const session = retireSessions.get(book.id);
            if (fromServer && session?.phase === 'queued' && book.job?.action === 'retire')
                retireSessions.delete(book.id);
            const retire = retireSessions.has(book.id) ? retireSessions.get(book.id) : null;
            const retireKey = retire ? retire.phase + ':' + retire.version : '';
            const key = JSON.stringify({
                ...book,
                cover: coverKey(book),
                job: book.job && {...book.job, progress: 0, total: 0},
                searches: displayIssues(book).filter(isSearching).map(searchKey),
                finalizationNotice: finalizationNotices.has(book.id)
            });
            const cover = coverKey(book), review = reviewKey(book);
            let saved = mounted.get(book.id);
            if (!saved || saved.key !== key || saved.review !== review || saved.retire !== retireKey) {
                const next = card(book);
                if (!saved) {
                    saved = {entry: next};
                    mounted.set(book.id, saved);
                } else {
                    const previous = saved.entry;
                    const oldHeading = previous.querySelector('.tpb-card-heading');
                    const newHeading = next.querySelector('.tpb-card-heading');
                    // Never detach an unchanged image, even when job state changes.
                    if (saved.cover !== cover)
                        oldHeading.querySelector('.tpb-cover-slot').replaceWith(newHeading.querySelector('.tpb-cover-slot'));
                    for (const selector of ['.tpb-card-info', '.tpb-card-actions']) {
                        const old = oldHeading.querySelector(selector);
                        const fresh = newHeading.querySelector(selector);
                        if (old && fresh) old.replaceWith(fresh);
                        else if (fresh) oldHeading.append(fresh);
                        else old?.remove();
                    }
                    // Keep the actively edited ISBN field and the review images.
                    const oldReview = previous.querySelector('.tpb-cover-review');
                    const newReview = next.querySelector('.tpb-cover-review');
                    if (saved.review !== review) {
                        if (oldReview && newReview) oldReview.replaceWith(newReview);
                        else if (newReview) oldHeading.after(newReview);
                        else oldReview?.remove();
                    }
                    const oldRetire = previous.querySelector('.tpb-retire-review');
                    const newRetire = next.querySelector('.tpb-retire-review');
                    if (saved.retire !== retireKey) {
                        if (oldRetire && newRetire) oldRetire.replaceWith(newRetire);
                        else if (newRetire) oldHeading.after(newRetire);
                        else oldRetire?.remove();
                    }
                    const oldList = previous.querySelector('.tpb-collected');
                    const newList = next.querySelector('.tpb-collected');
                    if (oldList && newList) oldList.replaceWith(newList);
                    else if (newList) previous.append(newList);
                    else oldList?.remove();
                }
                Object.assign(saved, {key, cover, review, retire:retireKey});
            }
            if (book.job && ['queued', 'running'].includes(book.job.status)) {
                const progress = saved.entry.querySelector('progress');
                if (progress) {
                    progress.max = Math.max(1, book.job.total);
                    progress.value = book.job.progress;
                }
                const status = saved.entry.querySelector('.tpb-job-state');
                const value = book.job.action + ' · ' + book.job.status + ' · ' + book.job.progress + '/' + book.job.total;
                if (status && status.textContent !== value) status.textContent = value;
            }
            if (saved.entry !== position) container.insertBefore(saved.entry, position);
            position = saved.entry.nextElementSibling;
            while (position?.classList.contains('tpb-placed-issue')) position = position.nextElementSibling;
        }
    }

    function renderPlaced(rows, grouped) {
        const container = el('books');
        const placements = (readingItems || []).filter(i => i.kind === 'issue' && i.book_id &&
            mounted.has(i.book_id) && !grouped.has(i.issue_id) && rows.some(row => Number(row.dataset.id) === i.issue_id));
        const ids = new Set(placements.map(i => i.issue_id));
        for (const [id, saved] of placedCards) {
            if (!ids.has(id)) { saved.observer.disconnect(); saved.table.remove(); placedCards.delete(id); }
        }
        const after = new Map();
        for (const item of placements) {
            const original = rows.find(row => Number(row.dataset.id) === item.issue_id);
            let saved = placedCards.get(item.issue_id);
            if (!saved || saved.original !== original) {
                saved?.observer.disconnect();
                saved?.table.remove();
                const table = node('table', '');
                table.className = 'tpb-placed-issue issues-table';
                const body = node('tbody', '');
                table.append(body);
                // Native rows remain in the native table for bulk monitoring,
                // socket updates and existing action handlers. Mirror the
                // controls and forward actions rather than duplicating logic.
                function mirror() {
                    const copy = original.cloneNode(true);
                    copy.hidden = false;
                    copy.removeAttribute('data-id');
                    for (const control of copy.querySelectorAll('[data-id]')) control.removeAttribute('data-id');
                    const nativeButtons = original.querySelectorAll('button');
                    [...copy.querySelectorAll('button')].forEach((control,i) => {
                        control.onclick = () => {
                            copy.querySelector('.issue-menu').open = false;
                            nativeButtons[i]?.click();
                        };
                    });
                    const title = copy.querySelector('.issue-title');
                    title.onclick = () => original.querySelector('.issue-title').click();
                    title.onkeydown = event => {
                        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); title.click(); }
                    };
                    body.replaceChildren(copy);
                }
                mirror();
                const observer = new MutationObserver(mirror);
                observer.observe(original, {subtree:true, attributes:true, childList:true, characterData:true});
                saved = {original, table, observer};
                placedCards.set(item.issue_id, saved);
            }
            const anchor = mounted.get(item.book_id).entry;
            if (item.side === 'before') {
                // The preceding item in this gap has already been placed.
                if (saved.table.nextElementSibling !== anchor) container.insertBefore(saved.table, anchor);
            } else {
                const last = after.get(item.book_id) || anchor;
                if (last.nextElementSibling !== saved.table) last.after(saved.table);
                after.set(item.book_id, saved.table);
            }
        }
        return ids;
    }

    function scheduleShelf(delay = 1200) {
        clearTimeout(refresh);
        refresh = setTimeout(async () => {
            if (pending || !form.hidden || !el('map').hidden) {
                refreshOnRelease = true;
                return;
            }
            try { await shelf(true); }
            catch (_) {
                // Back off so a struggling server is not polled every 2.5 s.
                shelfFailures++;
                scheduleShelf(Math.min(2500 * 2 ** (shelfFailures - 1), 60000));
            }
        }, delay);
    }

    async function shelf(background = false, request = null) {
        clearTimeout(refresh);
        const generation = ++shelfGeneration;
        // Fetch task state separately, but preserve book data if this endpoint fails.
        const [{result}, tasks] = await (request || fetchTPBShelf(parent.id, apiKey));
        shelfFailures = 0;
        if (generation !== shelfGeneration || (background && pending)) {
            refreshOnRelease = true;
            return;
        }
        if (tasks) activeSearches = new Set(tasks.result.filter(t => t.action === 'auto_search_issue')
            .map(t => t.volume_id + ':' + t.issue_id));
        shelfBooks = result;
        reconcile(result);
        const signature = JSON.stringify(result.map(b => [b.id,b.revision]));
        if (result.length && (readingItems === null || signature !== readingSignature)) {
            try {
                readingItems = (await fetchAPI(base + '/reading-order', apiKey)).result;
                readingSignature = signature;
            } catch (_) { /* The native list is still usable on an older image. */ }
        } else if (!result.length) readingItems = [];
        el('find-covers').disabled = !result.some(book => !book.cover &&
            !['queued', 'running'].includes(book.job?.status));
        const grouped = new Set(result.flatMap(book => displayIssues(book)
            .filter(item => item.volume_id === parent.id && item.issue_id).map(item => item.issue_id)));
        const rows = [...document.querySelectorAll('#issues-list tr[data-id]')];
        const placed = renderPlaced(rows, grouped);
        for (const row of rows) {
            const hidden = grouped.has(Number(row.dataset.id)) || placed.has(Number(row.dataset.id));
            if (row.hidden !== hidden) row.hidden = hidden;
        }
        const remaining = rows.filter(row => !row.hidden).length;
        document.getElementById('volume-issues').hidden = rows.length > 0 && remaining === 0;
        el('uncollected').hidden = !result.length || !remaining;
        const heading = 'TPBs' + (result.length ? ' · ' + result.length : '');
        if (el('heading').textContent !== heading) el('heading').textContent = heading;
        const busy = result.some(book => ['queued', 'running'].includes(book.job?.status));
        el('all').disabled = busy || !result.some(book => book.owned_count === book.issues.length &&
            !book.missing_extras && book.confidence !== 'estimated' && (!book.build?.verified || book.build.published === false || book.build.recovered.length === book.issues.length));
        if (!busy && (message.textContent === 'Verifying TPB and retiring duplicate originals…' ||
                /^Finalizing \d+ reviewed issue file\(s\)…$/.test(message.textContent)))
            message.textContent = '';
        if (busy || activeSearches.size || result.some(b => displayIssues(b).some(i => i.acquisition === 'queued')))
            scheduleShelf();
        if (!result.length && !background) message.textContent = 'No TPBs yet.';
        else if (message.textContent === 'No TPBs yet.' || message.textContent === 'Loading TPBs and issues…') message.textContent = '';
    }

    function renderReadingOrder(items) {
        const list = el('reading-list');
        list.replaceChildren();
        const books = items.filter(i => i.kind === 'tpb');
        for (const item of items) {
            const line = node('div', '');
            line.className = 'tpb-fields';
            line.append(node(item.kind === 'tpb' ? 'h3' : 'span',
                (item.kind === 'tpb' ? item.number : 'Issue #' + item.number) + ' · ' + item.title));
            if (item.kind === 'issue') {
                const select = node('select', '');
                select.setAttribute('aria-label', 'Place issue #' + item.number);
                select.add(new Option('Original issue order', ''));
                for (const book of books) {
                    select.add(new Option('Before ' + book.number + ' · ' + book.title, book.id + ':before'));
                    select.add(new Option('After ' + book.number + ' · ' + book.title, book.id + ':after'));
                }
                select.value = item.book_id ? item.book_id + ':' + item.side : '';
                select.disabled = !books.length;
                const save = button('Save position', () => run(async () => {
                    const [id, side] = select.value.split(':');
                    const response = await sendAPI('PUT', base + '/reading-order', apiKey, {}, {
                        issue_cv: item.id, book_id: id ? Number(id) : null, side: side || null});
                    readingItems = (await response.json()).result;
                    renderReadingOrder(readingItems);
                    await shelf();
                    message.textContent = 'Reading order saved. Komga synchronization queued.';
                }));
                line.append(select, save);
            }
            list.append(line);
        }
    }
    el('reading-order').onclick = () => run(async () => {
        const {result} = await fetchAPI(base + '/reading-order', apiKey);
        readingItems = result;
        renderReadingOrder(result);
        el('reading-panel').hidden = false;
        el('reading-panel').scrollIntoView({block:'start'});
    });
    el('reading-close').onclick = () => { el('reading-panel').hidden = true; };

    el('import-pullbox').onclick = () => run(async () => {
        message.textContent = 'Looking for existing Pullbox CBZs…';
        const response = await sendAPI('POST', base + '/import-pullbox', apiKey);
        const {result} = await response.json();
        await shelf();
        message.textContent = result.queued.length + ' Pullbox TPBs queued for verification' +
            (result.limited ? ' · Scan limit reached' : '') +
            (result.skipped.length ? ' · ' + result.skipped.map(s => s.file + ': ' + s.reason).join(' · ') : '') +
            (!result.queued.length && !result.skipped.length ? ' · No new indexed TPBs found' : '');
    });
	el('all').onclick = () => run(() => start('/assemble'));
	el('find-covers').onclick = () => run(async () => {
		const ids = shelfBooks.filter(book => !book.cover &&
			!['queued', 'running'].includes(book.job?.status)).map(book => book.id);
		coverBatch = {ids, index: 0, total: ids.length};
		await nextCover();
	});
	for (const action of el('shelf-menu').querySelectorAll('button')) {
		action.addEventListener('click', () => { el('shelf-menu').open = false; });
	}

	function invalidate() {
		reviewed = null;
        addPreview = null;
		el('review').replaceChildren();
		el('submit').textContent = 'Preview';
		el('submit').disabled = !selected.length || Boolean(editing?.missing_extras &&
            (!extraChoices?.length || extraChoices.some(cv => cv && !selected.some(i => i.comicvine_id === cv)) ||
            new Set(extraChoices.filter(Boolean)).size !== extraChoices.filter(Boolean).length));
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
        addMetadata = null;
        el('add-lookup').hidden = !!book;
        el('isbn-results').replaceChildren();
        el('lookup-code').value = '';
        el('map').hidden = true;
        selected = book ? [...book.issues] : [];
        extraChoices = (book?.extra_requirements || []).map(r => r.selected_cv);
        const extraPanel = el('extra-review');
        extraPanel.replaceChildren();
        pendingIssuesInput = node('textarea', '');
        pendingIssuesInput.rows = 3;
        pendingIssuesInput.placeholder = 'Series (year) #number';
        pendingIssuesInput.setAttribute('aria-label', 'Additional upcoming issues, one per line');
        const pendingField = node('label', 'Upcoming / unresolved issues (one per line: Series (year) #number)');
        pendingField.className = 'tpb-pending-field';
        pendingField.append(pendingIssuesInput);
        extraPanel.append(pendingField);
        if (book?.missing_extras) {
            extraPanel.append(node('p', 'Confirm each extra issue below, then arrange the complete reading order. No order is inferred.'));
            for (const [index, requirement] of (book.extra_requirements || []).entries()) {
                const select = node('select', '');
                select.add(new Option('Keep pending / not released', ''));
                for (const match of requirement.matches) {
                    select.add(new Option(label(match) + (match.owned ? ' · Owned' : ' · Missing') +
                        (!match.exact_year ? ' · Different run: verify' : ''), match.comicvine_id));
                }
                select.value = requirement.selected_cv || '';
                const field = node('label', requirement.label);
                field.append(select);
                extraPanel.append(field);
                if (!requirement.matches.length) extraPanel.append(node('small', 'Use the search icon on the TPB card to add this issue’s series.'));
                const initial = requirement.item;
                if (initial && !selected.some(i => i.comicvine_id === initial.comicvine_id)) selected.push(initial);
                select.onchange = () => {
                    const cv = Number(select.value) || null;
                    const match = requirement.matches.find(m => m.comicvine_id === cv);
                    const previous = extraChoices[index];
                    if (previous && previous !== cv) selected = selected.filter(i => i.comicvine_id !== previous);
                    extraChoices[index] = cv;
                    if (match && !selected.some(i => i.comicvine_id === cv)) selected.push(match);
                    renderOrder();
                };
            }
            extraPanel.append(node('p', 'If a series is missing, return to the TPB card and use its search icon. Remove any unwanted duplicate rows before saving.'));
        }
		el('title').value = book?.title || '';
		el('volume').value = book?.volume || '';
		el('isbn').value = book?.isbn || '';
		renderOrder();
		form.hidden = false;
		el('actions').hidden = el('books').hidden = true;
		if (book) el('title').focus();
	}

	function close() {
		form.hidden = el('add-lookup').hidden = true;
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
	// Exact ISBN search is an explicit review step, not a discovery scan.
	el('isbn-lookup').onsubmit = event => {
		event.preventDefault();
		run(async () => {
			const data = {isbn: el('lookup-code').value};
			const output = el('isbn-results');
			output.replaceChildren();
			const response = await sendAPI('POST', base + '/isbn', apiKey, {}, data);
			const {result} = await response.json();
			// Use the entered ISBN even if no provider confirms the contents.
            el('isbn').value = result.isbn || data.isbn;
            invalidate();
            renderCandidates(result, output);
		});
	};
    function renderCandidates(result, output) {
        output.replaceChildren();
			if (!result.candidates.length) output.append(node('p', 'No exact edition found. You can still enter the title and select issues below.'));
			for (const candidate of result.candidates) {
				const box = node('article', '');
                box.className = 'tpb-catalog-candidate';
				box.append(node('h3', (candidate.volume ? 'Vol. ' + candidate.volume + ' · ' : '') + candidate.title),
					node('p', [candidate.isbn, candidate.edition, candidate.publisher, candidate.published].filter(Boolean).join(' · ')),
					node('p', candidate.statement || 'No explicit collected issues found. Use the manual editor.'),
					node('small', candidate.source));
				if (!candidate.usable && !candidate.contents_usable) {
                    box.append(node('p', 'Exact contents or paperback format are not confirmed. Select issues manually.'));
                    box.append(button('Use title and ISBN', () => {
                        el('title').value = candidate.title;
                        el('isbn').value = candidate.isbn;
                        el('volume').value = candidate.volume || '';
                        addMetadata = null;
                        renderOrder();
                        el('title').scrollIntoView({block: 'center'});
                    }));
					output.append(box);
					continue;
				}
                if (candidate.edition === 'hardcover')
                    box.append(node('p', 'This ISBN is a hardcover edition. You can use its explicit contents; its edition will remain hardcover.'));
				box.append(node('p', 'Confirm the series run for every issue. The catalog order may differ from the printed book.'));
				const selectors = candidate.refs.map(ref => {
					const labelNode = node('label', ref.series_name + ' #' + ref.number + (ref.year ? ' (' + ref.year + ')' : ''));
					const select = node('select', '');
					select.add(new Option('Keep pending / not released', ''));
					for (const item of ref.matches) select.add(new Option(label(item) +
                        (item.owned ? ' · Owned' : item.upcoming ? ' · Upcoming' : item.owned === false ? ' · Missing' : '') +
                        (item.release_date ? ' · ' + item.release_date : ''), item.comicvine_id));
                    if (ref.current_run_year && ref.year !== ref.current_run_year) {
                        select.add(new Option('Keep pending in this series (' + ref.current_run_year + ')', 'parent-pending'));
                        select.value = 'parent-pending';
                    } else if (ref.matches.length === 1 && (ref.matches[0].parent || ref.year)) {
                        select.value = ref.matches[0].comicvine_id;
                    }
					labelNode.append(select);
					box.append(labelNode);
                    if (!ref.matches.length) {
                        box.append(node('small', 'This issue remains required. Refresh the series when it becomes available.'));
                    }
                    return select;
				});
				const add = button('Use this TPB', () => run(() => {
					const choices = selectors.map((select, i) => candidate.refs[i].matches.find(m => m.comicvine_id === Number(select.value)));
                    const refs = choices.filter(Boolean);
                    if (!refs.some(r => r.parent))
                        throw Error('Confirm at least one issue from this series.');
                    const extras = candidate.refs.flatMap((r,i) => {
                        if (choices[i]) return [];
                        const year = selectors[i].value === 'parent-pending' ? r.current_run_year : r.year;
                        return [r.series_name + (year ? ' (' + year + ')' : '') + ' #' + r.number];
                    });
					if (new Set(refs.map(r => r.comicvine_id)).size !== refs.length) throw Error('Duplicate issue. Review the list.');
                        if (shelfBooks.some(b => b.isbn === candidate.isbn ||
                            (candidate.volume && b.volume === candidate.volume)))
                            throw Error('This TPB is already on the shelf. Edit the existing card or choose a different ISBN.');
                        selected = refs;
                        el('title').value = candidate.title;
                        el('volume').value = candidate.volume || '';
                        el('isbn').value = candidate.isbn;
                        addMetadata = {isbn: candidate.isbn, confidence: 'manual', edition: candidate.edition,
                            evidence: candidate.source + '\nCatalog lists: ' + candidate.statement};
                        pendingIssuesInput.value = extras.join('\n');
                        if (candidate.publisher) addMetadata.publisher = candidate.publisher;
                        if (/^\d{4}-\d{2}-\d{2}$/.test(candidate.published)) addMetadata.published = candidate.published;
                        renderOrder();
                        output.replaceChildren(node('p', extras.length ?
                            extras.length + ' unresolved issues are included below and will remain required. They will be matched when available.' :
                            'Issues filled in. Review the reading order, then Preview and Save TPB.'));
                        el('title').scrollIntoView({block: 'center'});
                        return;
				}));
				add.disabled = !candidate.refs.some(r => r.matches.some(m => m.parent));
				box.append(add);
                if (shelfBooks.some(b => candidate.volume && b.volume === candidate.volume)) {
                    box.append(button('Edit manually', () => {
                        el('title').value = candidate.title;
                        el('isbn').value = candidate.isbn;
                        el('volume').value = candidate.volume || '';
                        selected = selectors.flatMap((select, i) => candidate.refs[i].matches.filter(m =>
                            m.comicvine_id === Number(select.value)));
                        addMetadata = {isbn: candidate.isbn, confidence: 'manual', edition: candidate.edition,
                            evidence: candidate.source + '\nCatalog lists: ' + candidate.statement};
                        const remaining = candidate.refs.flatMap((r,i) => {
                            if (selected.some(m => m.comicvine_id === Number(selectors[i].value))) return [];
                            const year = selectors[i].value === 'parent-pending' ? r.current_run_year : r.year;
                            return [r.series_name + (year ? ' (' + year + ')' : '') + ' #' + r.number];
                        });
                        pendingIssuesInput.value = remaining.join('\n');
                        renderOrder();
                        message.textContent = 'Only confirmed issues were filled. Unresolved issues remain required after saving.';
                        el('title').scrollIntoView({block: 'center'});
                    }));
                }
                output.append(box);
			}
            if (result.notices.length || Object.keys(result.provider_results || {}).length) {
				const details = node('details', '');
				details.append(node('summary', 'Catalog diagnostics'), ...[...new Set(result.notices)].map(n => node('p', n)));
                if (result.provider_results) for (const [source, status] of Object.entries(result.provider_results))
                    details.append(node('p', source + ' · ' + status));
				output.append(details);
			}
    }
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
            if (book.notice) review.append(node('p', book.notice));
		}
		confirmation = result.token;
		el('map-submit').textContent = 'Confirm ' + result.books.length + ' books';
	});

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
                const upcoming = pendingIssuesInput.value.split('\n').map(x => x.trim()).filter(Boolean);
                if (upcoming.length > 100 || upcoming.some(x => x.length > 255 || !/^[^;]+\s+#\s*\d{1,6}$/.test(x)))
                    throw Error('Enter upcoming issues as Series (year) #number, one per line.');
				const data = {
					title: el('title').value, volume: Number(el('volume').value) || null,
					isbn: el('isbn').value, issues: selected.map(i => ({comicvine_id: i.comicvine_id}))
				};
                // Preview the complete draft, including pending references.
                const keptPending = editing ? (editing.extra_requirements || [])
                    .filter((r,i) => !extraChoices[i]).map(r => r.label) : [];
				const response = await sendAPI('POST', base + '/preview', apiKey, {},
                    {...data, pending_issues: [...new Set([...keptPending, ...upcoming])]});
				const {result} = await response.json();
				el('review').replaceChildren(card(result, true));
                if (!editing) {
                    const list = (await fetchAPI(mapURL, apiKey)).result.books;
                    if (data.isbn && list.some(b => b.isbn && b.isbn === result.isbn))
                        throw Error('This ISBN is already on the shelf.');
                    if (data.volume && list.some(b => b.volume === data.volume))
                        throw Error('This volume number is already on the shelf.');
                    const book = {...data, isbn: result.isbn};
                    if (addMetadata?.isbn === result.isbn) Object.assign(book, addMetadata);
                    if (upcoming.length) book.missing_extras = [...new Set(upcoming)];
                    const parentNumbers = new Map(parent.issues.map(i => [i.comicvine_id, Number(i.issue_number)]));
                    const first = b => Math.min(Infinity, ...b.issues.map(i => parentNumbers.get(i.comicvine_id))
                        .filter(n => Number.isFinite(n)));
                    const start = first(book);
                    const pos = list.findIndex(b => start < first(b) ||
                        (!Number.isFinite(start) && book.volume && b.volume && b.volume > book.volume));
                    list.splice(pos < 0 ? list.length : pos, 0, book);
                    const map = {books: list};
                    const preview = await sendAPI('POST', mapURL, apiKey, {}, map);
                    const mapResult = (await preview.json()).result;
                    addPreview = {map, token: mapResult.token};
                    el('review').replaceChildren(card(mapResult.books[pos < 0 ? list.length - 1 : pos], true));
                }
                reviewed = data;
				el('submit').textContent = 'Save TPB';
				return;
			}
			if (editing) {
				await sendAPI('PUT', base + '/' + editing.id, apiKey, {},
					{...reviewed, revision: editing.revision,
                     pending_issues: pendingIssuesInput.value.split('\n').map(x => x.trim()).filter(Boolean),
                     ...(editing.missing_extras ? {extra_choices: extraChoices} : {})});
			} else {
				await sendAPI('PUT', mapURL, apiKey, {}, addPreview);
			}
			await close();
		});
	};
	document.addEventListener('click', event => {
		for (const menu of el('panel').querySelectorAll('.tpb-menu[open]'))
			if (!menu.contains(event.target)) menu.open = false;
	});
	document.addEventListener('keydown', event => {
		if (event.key !== 'Escape') return;
		for (const menu of el('panel').querySelectorAll('.tpb-menu[open]')) {
			menu.open = false;
			menu.querySelector('summary').focus();
		}
	});
	// Initial load is part of the main series page, no TPB tab to activate.
	window.addEventListener('kapowarr:issues-updated', () => {
		if (pending || !form.hidden || !el('map').hidden) refreshOnRelease = true;
		else scheduleShelf(150);
	});
	run(async () => {
		message.textContent = 'Loading TPBs and issues…';
		try { await shelf(false, initialShelf); }
		finally {
			document.getElementById('volume-issues').classList.remove('tpb-initializing');
		}
	});
}
