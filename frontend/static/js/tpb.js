// Use Kapowarr's existing authenticated library, including unmonitored issues.
function setupTPBs(parent, apiKey) {
	const base = '/volumes/' + parent.id + '/tpbs';
	const el = name => document.getElementById('tpb-' + name);
	const form = el('form');
	const series = el('series');
	const issue = el('issue');
	const message = el('status');
	let current, selected, reviewed, editing, addMetadata, addPreview, extraChoices;
	let pending = false;
	const expanded = new Set();
	const previouslyAssembled = new Set();
	let refreshOnRelease = false;
	let shelfBooks = [];
	let coverSession = null;
	let coverBatch = null;
	const mounted = new Map();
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

	async function run(action) {
		if (pending) return;
		pending = true;
		el('map').disabled = el('add-lookup').disabled = form.querySelector('fieldset').disabled = true;
		el('panel').setAttribute('aria-busy', 'true');
		
		try {
			await action();
		} catch (error) {
			const body = error instanceof Response ? await error.json().catch(() => null) : null;
			message.textContent = body?.error || error.message || 'Could not load TPB data. Please retry.';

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
			!item.owned && item.issue_id && item.volume_id && item.acquisition === 'none');
	}


    function displayIssues(book) {
        const items = [...book.issues];
        for (const r of book.extra_requirements || []) {
            if (r.item && items.some(i => i.comicvine_id === r.item.comicvine_id)) continue;
            items.push(r.item ? {...r.item, extra: true} : {extra: true, extraLabel: r.label,
                owned: false, file_ids: [], shared_file_ids: [], verified_tpb_ids: [],
                series_name: r.series_name, number: r.number, year: r.year, matches: r.matches});
        }
        return items;
    }

    async function findExtra(book, extraLabel, seriesCv) {
        const response = await sendAPI('POST', base + '/' + book.id + '/resolve-extra', apiKey, {},
            seriesCv ? {label: extraLabel, series_cv: seriesCv} : {label: extraLabel});
        const {result} = await response.json();
        if (result.choices) {
            const choices = result.choices;
            const names = choices.map((c, i) => (i + 1) + '. ' + c.series_name + ' (' + (c.year || 'unknown year') + ')');
            const answer = window.prompt('Confirm the exact series run for ' + extraLabel + ':\n' + names.join('\n'), choices.length === 1 ? '1' : '');
            if (answer === null) return;
            const index = Number(answer) - 1;
            if (!Number.isInteger(index) || !choices[index]) throw Error('Select a series from the list.');
            return findExtra(book, extraLabel, choices[index].series_cv);
        }
        const item = result.item;
        if (!item?.issue_id) throw Error('Issue could not be resolved.');
        expanded.add(book.id);
        await shelf();
        message.textContent = item.owned ? 'Issue already owned · confirm the extra issues and reading order.' :
            'Issue found in ' + label(item) + ' · confirm the extra issues and reading order.';
        if (!item.owned && item.acquisition === 'none') {
            const queued = await queueSearch(item);
            await shelf();
            message.textContent = (queued ? 'Issue search queued' : 'Issue search already in progress') +
                ' · confirm the extra issues and reading order.';
        }
    }

    const searchKey = item => item.volume_id + ':' + item.issue_id;
    const isSearching = item => activeSearches.has(searchKey(item));

    async function queueSearch(item) {
        const key = searchKey(item);
        if (isSearching(item) || item.owned || item.acquisition !== 'none') return false;
        await sendAPI('POST', '/system/tasks', apiKey, {}, {
            cmd: 'auto_search_issue', volume_id: item.volume_id, issue_id: item.issue_id,
            explicit: true
        });
        activeSearches.add(key);
        return true;
    }

    async function searchIssue(item) {
        if (await queueSearch(item)) {
            message.textContent = 'Issue search queued · ' + label(item);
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
        message.textContent = queued + ' issue search' + (queued === 1 ? '' : 'es') + ' queued' +
            (failures ? ' · ' + failures + ' could not be queued' : '') +
            (!queued && !failures ? ' · no eligible missing issues (already queued or unresolved)' : '');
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

	async function nextCover() {
		coverSession = null;
		if (coverBatch) {
			while (coverBatch.ids.length) {
				const id = coverBatch.ids.shift();
				coverBatch.index++;
				const book = shelfBooks.find(b => b.id === id);
				if (book && !book.cover && !['queued', 'running'].includes(book.job?.status)) {
					await coverLookup(book);
					return;
				}
			}
			coverBatch = null;
			message.textContent = 'Cover review complete.';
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
			const provider = result.source.includes('penguinrandomhouse') || result.source.includes('prhcomics') ?
				'Publisher' : 'Open Library';
			if (result.title) candidate.append(node('strong', result.title));
			candidate.append(picture, node('p', result.width + ' × ' + result.height +
				' · ' + result.quality + ' · ISBN ' + result.isbn + ' · ' + provider),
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
        const otherSeries = hasExtras || members.some(item => item.volume_id !== parent.id);
		const state = hasExtras ? (assembled ? 'Assembled · extra issues need review' : 'Confirm extra issues and reading order') : assembled ? (build.published === false ? 'Assembled · not in library' : 'Assembled') : restored ? 'Disassembled' : build && !build.verified ?
			(build.problem || 'Archive missing or changed') : book.confidence === 'estimated' ? 'Review boundaries' : owned === total ? 'Ready to assemble' :
			(total - owned) + ' issues missing';
		const numbers = book.issues.map(item => String(item.number ?? ''));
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
            build.retained + ' original file(s) retained · review shared or different sources'));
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
		if (job?.error && (!assembled || ['cover','publish','assemble','disassemble','import'].includes(job.action))) {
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
				const source = item.extraLabel ? (item.matches?.length ? 'Select the exact series run' : 'Series or issue not in library') : item.file_ids.length ? 'Owned' : item.verified_tpb_ids.length ? 'Owned in verified TPB' :
					item.shared_file_ids.length ? 'Owned · shared file' : !item.issue_id ? 'Outside library' :
					item.acquisition === 'queued' ? 'In queue' : isSearching(item) ? 'Searching…' :
					!item.monitored || !item.series_monitored ? 'Missing · Unmonitored' : 'Missing';
				const check = checks.get(item.comicvine_id);
				description.append(node('span', item.extraLabel || label(item)), node('small', source + (item.extra && !item.extraLabel ? ' · Confirm reading order' : '') + (check ? ' · ' + check.reason : '')));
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
                    control.disabled = searching || item.acquisition !== 'none';
                    if (searching) control.querySelector('img').classList.add('spinning');
                    line.append(control);
                    if (typeof showManualSearch === 'function' && item.acquisition === 'none') {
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
                        const publish = button(build.published ? 'Finalize TPB' : 'Publish to library', () => act('publish'));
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
                            message.textContent = 'Search missing issues individually below. No monitoring changes required.';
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

	async function start(path) {
		const response = await sendAPI('POST', base + path, apiKey);
        const {result} = await response.json();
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

    function reconcile(books) {
        const container = el('books');
        const ids = new Set(books.map(b => b.id));
        for (const [id, saved] of mounted) {
            if (!ids.has(id)) { saved.entry.remove(); mounted.delete(id); }
        }
        let position = container.firstElementChild;
        for (const book of books) {
            const key = JSON.stringify({
                ...book,
                cover: coverKey(book),
                job: book.job && {...book.job, progress: 0, total: 0},
                searches: displayIssues(book).filter(isSearching).map(searchKey)
            });
            const cover = coverKey(book), review = reviewKey(book);
            let saved = mounted.get(book.id);
            if (!saved || saved.key !== key || saved.review !== review) {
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
                    const oldList = previous.querySelector('.tpb-collected');
                    const newList = next.querySelector('.tpb-collected');
                    if (oldList && newList) oldList.replaceWith(newList);
                    else if (newList) previous.append(newList);
                    else oldList?.remove();
                }
                Object.assign(saved, {key, cover, review});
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
        }
    }

    function scheduleShelf(delay = 1200) {
        clearTimeout(refresh);
        refresh = setTimeout(async () => {
            if (pending || !form.hidden || !el('map').hidden) {
                refreshOnRelease = true;
                return;
            }
            try { await shelf(true); }
            catch (_) { scheduleShelf(2500); }
        }, delay);
    }

    async function shelf(background = false) {
        clearTimeout(refresh);
        const generation = ++shelfGeneration;
        // Fetch task state separately, but preserve book data if this endpoint fails.
        const [{result}, tasks] = await Promise.all([
            fetchAPI(base, apiKey),
            fetchAPI('/system/tasks', apiKey).catch(() => null)
        ]);
        if (generation !== shelfGeneration || (background && pending)) {
            refreshOnRelease = true;
            return;
        }
        if (tasks) activeSearches = new Set(tasks.result.filter(t => t.action === 'auto_search_issue')
            .map(t => t.volume_id + ':' + t.issue_id));
        shelfBooks = result;
        reconcile(result);
        el('find-covers').disabled = !result.some(book => !book.cover &&
            !['queued', 'running'].includes(book.job?.status));
        const grouped = new Set(result.flatMap(book => book.issues
            .filter(item => item.volume_id === parent.id && item.issue_id).map(item => item.issue_id)));
        const rows = [...document.querySelectorAll('#issues-list tr[data-id]')];
        for (const row of rows) row.hidden = grouped.has(Number(row.dataset.id));
        const remaining = rows.filter(row => !row.hidden).length;
        document.getElementById('volume-issues').hidden = rows.length > 0 && remaining === 0;
        el('uncollected').hidden = !result.length || !remaining;
        const heading = 'TPBs' + (result.length ? ' · ' + result.length : '');
        if (el('heading').textContent !== heading) el('heading').textContent = heading;
        const busy = result.some(book => ['queued', 'running'].includes(book.job?.status));
        el('all').disabled = busy || !result.some(book => book.owned_count === book.issues.length &&
            !book.missing_extras && book.confidence !== 'estimated' && (!book.build?.verified || book.build.published === false || book.build.recovered.length === book.issues.length));
        if (busy || activeSearches.size || result.some(b => displayIssues(b).some(i => i.acquisition === 'queued')))
            scheduleShelf();
        if (!result.length && !background) message.textContent = 'No TPBs yet.';
        else if (message.textContent === 'No TPBs yet.') message.textContent = '';
    }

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
            (!extraChoices?.length || extraChoices.some(cv => !cv || !selected.some(i => i.comicvine_id === cv)) ||
            new Set(extraChoices).size !== extraChoices.length));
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
        if (book?.missing_extras) {
            extraPanel.append(node('p', 'Confirm each extra issue below, then arrange the complete reading order. No order is inferred.'));
            for (const [index, requirement] of (book.extra_requirements || []).entries()) {
                const select = node('select', '');
                select.add(new Option('Select exact issue', ''));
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
		el('scan-results').replaceChildren();
		el('scan-status').textContent = '';
		el('discovery').open = false;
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
            renderCandidates(result, output, false);
		});
	};
    function renderCandidates(result, output, discovery) {
        output.replaceChildren();
			if (!result.candidates.length) output.append(node('p', discovery ?
            (result.started && !result.more && !result.scanned && !result.already_saved ? 'No ISBNs could be checked. Review catalog diagnostics or add a TPB by ISBN.' : (result.already_saved ? 'Found existing TPBs on this shelf. No new confirmed collections.' : 'No new confirmed collections. Review the catalog results below.')) :
            'No exact edition found. You can still enter the title and select issues below.'));
			for (const candidate of result.candidates) {
				const box = node('article', '');
                box.className = 'tpb-catalog-candidate';
				box.append(node('h3', (candidate.volume ? 'Vol. ' + candidate.volume + ' · ' : '') + candidate.title),
					node('p', [candidate.isbn, candidate.edition, candidate.publisher, candidate.published].filter(Boolean).join(' · ')),
					node('p', candidate.statement || 'No explicit collected issues found. Use the manual editor.'),
					node('small', candidate.source));
				if (!candidate.usable) {
                    box.append(node('p', 'Exact contents or paperback format are not confirmed. Select issues manually.'));
                    if (!discovery) box.append(button('Use title and ISBN', () => {
                        el('title').value = candidate.title;
                        el('isbn').value = candidate.isbn;
                        el('volume').value = candidate.volume || '';
                        addMetadata = null;
                        selected = [];
                        renderOrder();
                        el('title').scrollIntoView({block: 'center'});
                    }));
					output.append(box);
					continue;
				}
				box.append(node('p', 'Confirm the series run for every issue. The catalog order may differ from the printed book.'));
				const selectors = candidate.refs.map(ref => {
					const labelNode = node('label', ref.series_name + ' #' + ref.number + (ref.year ? ' (' + ref.year + ')' : ''));
					const select = node('select', '');
					select.add(new Option(ref.matches.length ? 'Select the exact run' : 'Not in local catalog', ''));
					for (const item of ref.matches) select.add(new Option(label(item) + (item.owned === true ? ' · Owned' : item.owned === false ? ' · Missing' : ''), item.comicvine_id));
					if (ref.matches.length === 1) select.value = ref.matches[0].comicvine_id;
					labelNode.append(select);
					box.append(labelNode);
                    if (!ref.matches.length) {
                        const link = node('a', 'Add series to library, then refresh matches');
                        link.href = url_base + '/add';
                        link.target = '_blank';
                        link.rel = 'noopener';
                        box.append(link);
                    }
                    return select;
				});
				const add = button(discovery ? 'Add to draft' : 'Use this TPB', () => run(() => {
					const choices = selectors.map((select, i) => candidate.refs[i].matches.find(m => m.comicvine_id === Number(select.value)));
                    const refs = choices.filter(Boolean);
                    if (!refs.some(r => r.parent))
                        throw Error('Confirm at least one issue from this series.');
                    const extras = candidate.refs.filter((r, i) => !choices[i]).map(r =>
                        r.series_name + (r.year ? ' (' + r.year + ')' : '') + ' #' + r.number);
					if (new Set(refs.map(r => r.comicvine_id)).size !== refs.length) throw Error('Duplicate issue. Review the list.');
					if (!discovery) {
                        if (shelfBooks.some(b => b.isbn === candidate.isbn ||
                            (candidate.volume && b.volume === candidate.volume)))
                            throw Error('This TPB is already on the shelf. Edit the existing card or choose a different ISBN.');
                        selected = refs;
                        el('title').value = candidate.title;
                        el('volume').value = candidate.volume || '';
                        el('isbn').value = candidate.isbn;
                        addMetadata = {isbn: candidate.isbn, confidence: 'manual', edition: candidate.edition,
                            evidence: candidate.source + '\nCatalog lists: ' + candidate.statement};
                        if (extras.length) addMetadata.missing_extras = extras;
                        if (candidate.publisher) addMetadata.publisher = candidate.publisher;
                        if (/^\d{4}-\d{2}-\d{2}$/.test(candidate.published)) addMetadata.published = candidate.published;
                        renderOrder();
                        output.replaceChildren(node('p', extras.length ?
                            extras.length + ' unresolved issues will remain required. Save the draft, then review them on the card.' :
                            'Issues filled in. Review the reading order, then Preview and Save TPB.'));
                        el('title').scrollIntoView({block: 'center'});
                        return;
                    }
                    const list = parseMap();
                    const existing = list.findIndex(book => book.isbn === candidate.isbn);
					if (candidate.volume && list.some((b, i) => i !== existing && b.volume === candidate.volume))
						throw Error('This volume number is already used. Review the existing draft entry first.');
					const book = {title: candidate.title, volume: candidate.volume, isbn: candidate.isbn,
						confidence: 'manual', edition: 'paperback', evidence: candidate.source + '\nCatalog lists: ' + candidate.statement,
						issues: refs.map(r => ({comicvine_id: r.comicvine_id}))};
					if (extras.length) book.missing_extras = extras;
                    if (candidate.publisher) book.publisher = candidate.publisher;
					if (/^\d{4}-\d{2}-\d{2}$/.test(candidate.published)) book.published = candidate.published;
					if (existing >= 0) {
						if (discovery) throw Error('This ISBN is already in the draft.');
						if (!window.confirm('Replace this ISBN in the draft? No saved TPB changes until you confirm boundaries.')) return;
						if (list[existing].book_id) book.book_id = list[existing].book_id;
						list[existing] = book;
					} else {
						// Suggest placement by known parent issue numbers only. Never renumber books.
						const first = Math.min(...refs.filter(r => r.parent).map(r => Number(r.number)));
						const pos = list.findIndex(b => {
							const known = (b.issues || []).map(i => result.parent_numbers[String(i.comicvine_id)])
								.filter(n => Number.isInteger(n));
							const start = b.issue_range?.[0] ?? (known.length ? Math.min(...known) : null);
							return start !== null ? start > first : book.volume && b.volume && b.volume > book.volume;
						});
						list.splice(pos < 0 ? list.length : pos, 0, book);
					}
					showMap(list);
					if (discovery) {
                        box.replaceChildren(node('p', 'Added to draft · ' + candidate.title));
                    } else output.replaceChildren(node('p', 'Added to draft. Adjust book order with Up / Down, then preview boundaries.'));
				}));
				add.disabled = !candidate.refs.some(r => r.matches.some(m => m.parent)) ||
                    (discovery && parseMap().some(b => b.isbn === candidate.isbn));
				box.append(add);
                if (!discovery && shelfBooks.some(b => candidate.volume && b.volume === candidate.volume)) {
                    box.append(button('Edit manually', () => {
                        el('title').value = candidate.title;
                        el('isbn').value = candidate.isbn;
                        el('volume').value = candidate.volume || '';
                        selected = selectors.flatMap((select, i) => candidate.refs[i].matches.filter(m =>
                            m.comicvine_id === Number(select.value)));
                        addMetadata = {isbn: candidate.isbn, confidence: 'manual', edition: candidate.edition,
                            evidence: candidate.source + '\nCatalog lists: ' + candidate.statement};
                        const remaining = candidate.refs.filter((r,i) => !selected.some(m => m.comicvine_id === Number(selectors[i].value)));
                        if (remaining.length) addMetadata.missing_extras = remaining.map(r =>
                            r.series_name + (r.year ? ' (' + r.year + ')' : '') + ' #' + r.number);
                        renderOrder();
                        message.textContent = 'Only confirmed issues were filled. Unresolved issues remain required after saving.';
                        el('title').scrollIntoView({block: 'center'});
                    }));
                }
                if (discovery) box.append(button('Reject suggestion', () => run(async () => {
                    renderDiscovery(await scanRequest({action: 'reject', id: candidate.id}));
                })));
                output.append(box);
			}
			if (discovery && result.review_candidates?.length) {
                output.append(node('h3', 'Editions needing manual review'));
                for (const candidate of result.review_candidates) {
                    const box = node('article', '');
                    box.className = 'tpb-catalog-candidate';
                    box.append(node('strong', candidate.title), node('p', [candidate.isbn, candidate.published].filter(Boolean).join(' · ')),
                        node('p', candidate.listing_only ? 'Catalog ISBN hint only; edition, run and issues not confirmed.' :
                            'Exact boundaries or series run not confirmed. No issues added automatically.'));
                    box.append(button('Review in Add TPB', () => run(async () => {
                        if (!window.confirm('Leave the current boundaries draft? Unsaved changes will not be kept.')) return;
                        await edit(null);
                        el('title').value = candidate.title;
                        el('isbn').value = candidate.isbn;
                        el('volume').value = candidate.volume || '';
                        el('lookup-code').value = candidate.isbn;
                        renderOrder();
                        el('title').scrollIntoView({block: 'center'});
                    })));
                    output.append(box);
                }
            }
            if (result.notices.length || Object.keys(result.provider_results || {}).length) {
				const details = node('details', '');
				details.append(node('summary', 'Catalog diagnostics'), ...[...new Set(result.notices)].map(n => node('p', n)));
                if (result.provider_results) for (const [source, status] of Object.entries(result.provider_results))
                    details.append(node('p', source + ' · ' + status));
				output.append(details);
			}
    }
    let stopScan = false;
    const discoveryURL = base + '/discovery';
    async function scanRequest(body) {
        const response = await sendAPI('POST', discoveryURL, apiKey, {}, body);
        return (await response.json()).result;
    }
    function renderDiscovery(result) {
        el('scan-status').textContent = (result.started ? result.scanned + ' ISBNs checked · ' +
            result.queued + ' queued · ' + result.candidates.length + ' new suggestions' +
            (result.already_saved ? ' · ' + result.already_saved + ' already on shelf' : '') +
            (result.review_candidates?.length ? ' · ' + result.review_candidates.length + ' to review manually' : '') +
            (result.failed_isbns ? ' · ' + result.failed_isbns + ' ISBN lookups unavailable' : '') +
            (result.more ? ' · More to check' : (result.scanned || result.already_saved) ? ' · Scan finished' : ' · Scan incomplete: no ISBNs checked') : 'Ready to scan') +
            (result.notices.length ? ' · Some sources unavailable or limited' : '');
        el('restore-scan').hidden = !result.rejected;
        renderCandidates(result, el('scan-results'), true);
    }
    async function refreshDiscovery() {
        renderDiscovery((await fetchAPI(discoveryURL, apiKey)).result);
    }
    async function discover(restart = false) {
        stopScan = false;
        el('stop-scan').hidden = false;
        for (const id of ['scan', 'restart-scan', 'refresh-scan']) el(id).disabled = true;
        try {
            // Resumable batches keep each HTTP request bounded. Stop between batches.
            for (let i = 0; i < 64 && !stopScan; i++) {
                el('scan-status').textContent = 'Checking catalog batch…';
                const result = await scanRequest({action: restart && i === 0 ? 'restart' : 'scan'});
                renderDiscovery(result);
                if (!result.more) break;
            }
        } finally {
            el('stop-scan').hidden = true;
            for (const id of ['scan', 'restart-scan', 'refresh-scan']) el(id).disabled = false;
        }
    }
    // Run one-click discovery from the series page, in the existing reviewable draft.
    el('discover').onclick = () => run(async () => {
        openMap(JSON.stringify((await fetchAPI(mapURL, apiKey)).result));
        el('discovery').open = true;
        await refreshDiscovery();
        await discover();
    });
    el('scan').onclick = () => run(() => discover());
    el('restart-scan').onclick = () => run(() => discover(true));
    el('stop-scan').onclick = () => { stopScan = true; };
    el('refresh-scan').onclick = () => run(refreshDiscovery);
    el('restore-scan').onclick = () => run(async () => renderDiscovery(await scanRequest({action: 'restore'})));
    el('discovery').addEventListener('toggle', () => {
        if (el('discovery').open && !pending) run(refreshDiscovery);
    });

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
				const data = {
					title: el('title').value, volume: Number(el('volume').value) || null,
					isbn: el('isbn').value, issues: selected.map(i => ({comicvine_id: i.comicvine_id}))
				};
				const response = await sendAPI('POST', base + '/preview', apiKey, {}, data);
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
					{...reviewed, revision: editing.revision, ...(editing.missing_extras ? {extra_choices: extraChoices} : {})});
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
		try { await shelf(); }
		finally {
			document.getElementById('volume-issues').classList.remove('tpb-initializing');
		}
	});
}
