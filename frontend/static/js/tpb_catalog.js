// Editions found by ISBN: show each one and fill the Add TPB form from the
// choice. The form itself stays with the series page.
function createTPBCatalog({node, button, el, run, label, message, books, renderOrder,
        pendingInput, setSelected, setMetadata}) {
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
                        setMetadata(null);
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
                        if (books().some(b => b.isbn === candidate.isbn ||
                            (candidate.volume && b.volume === candidate.volume)))
                            throw Error('This TPB is already on the shelf. Edit the existing card or choose a different ISBN.');
                        setSelected(refs);
                        el('title').value = candidate.title;
                        el('volume').value = candidate.volume || '';
                        el('isbn').value = candidate.isbn;
                        const metadata = {isbn: candidate.isbn, confidence: 'manual', edition: candidate.edition,
                            evidence: candidate.source + '\nCatalog lists: ' + candidate.statement};
                        pendingInput().value = extras.join('\n');
                        if (candidate.publisher) metadata.publisher = candidate.publisher;
                        if (/^\d{4}-\d{2}-\d{2}$/.test(candidate.published)) metadata.published = candidate.published;
                        setMetadata(metadata);
                        renderOrder();
                        output.replaceChildren(node('p', extras.length ?
                            extras.length + ' unresolved issues are included below and will remain required. They will be matched when available.' :
                            'Issues filled in. Review the reading order, then Preview and Save TPB.'));
                        el('title').scrollIntoView({block: 'center'});
                        return;
				}));
				add.disabled = !candidate.refs.some(r => r.matches.some(m => m.parent));
				box.append(add);
                if (books().some(b => candidate.volume && b.volume === candidate.volume)) {
                    box.append(button('Edit manually', () => {
                        el('title').value = candidate.title;
                        el('isbn').value = candidate.isbn;
                        el('volume').value = candidate.volume || '';
                        const chosen = selectors.flatMap((select, i) => candidate.refs[i].matches.filter(m =>
                            m.comicvine_id === Number(select.value)));
                        const metadata = {isbn: candidate.isbn, confidence: 'manual', edition: candidate.edition,
                            evidence: candidate.source + '\nCatalog lists: ' + candidate.statement};
                        setSelected(chosen);
                        setMetadata(metadata);
                        const remaining = candidate.refs.flatMap((r,i) => {
                            if (chosen.some(m => m.comicvine_id === Number(selectors[i].value))) return [];
                            const year = selectors[i].value === 'parent-pending' ? r.current_run_year : r.year;
                            return [r.series_name + (year ? ' (' + year + ')' : '') + ' #' + r.number];
                        });
                        pendingInput().value = remaining.join('\n');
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

    return {render: renderCandidates};
}
