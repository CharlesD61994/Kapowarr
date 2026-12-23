// Reviewing and removing retained individual copies ("Finalize TPB"). The
// series page passes in the few things this needs; review state lives here.
// refresh() redraws the cards without asking the server again.
function createTPBRetire({base, apiKey, node, button, shelf, scheduleShelf, refresh, onQueued}) {
    const retireSessions = new Map();

    async function retireError(error) {
        const body = error instanceof Response ? await error.json().catch(() => null) : null;
        return body?.error || (error instanceof Response ? 'Server error (HTTP ' + error.status + ')' :
            error.message || 'Could not review retained files. Please retry.');
    }

    async function reviewRetained(book) {
        const previous = retireSessions.get(book.id);
        if (['loading','submitting','queued'].includes(previous?.phase)) return;
        const session = {phase:'loading', version:0, files:[], selected:new Set(), error:''};
        retireSessions.set(book.id, session);
        refresh();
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
            refresh();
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
            refresh();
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
        refresh();
        try {
            await sendAPI('POST',base + '/' + book.id + '/retire',apiKey,{}, {approvals});
        } catch (error) {
            session.phase = 'review';
            session.error = await retireError(error);
            session.version++;
            refresh();
            return;
        }
        onQueued(book.id);
        session.phase = 'queued';
        session.version++;
        refresh();
        try { await shelf(); }
        catch (error) {
            if (retireSessions.get(book.id) === session) {
                session.error = await retireError(error);
                session.version++;
                refresh();
                scheduleShelf(2500);
            }
        }
    }

    return {
        render: renderRetireReview,
        review: reviewRetained,
        isOpen: id => retireSessions.has(id),
        phase: id => retireSessions.get(id)?.phase,
        // Changes whenever the open review needs to be drawn again.
        key(id) {
            const session = retireSessions.get(id);
            return session ? session.phase + ':' + session.version : '';
        },
        forget: id => retireSessions.delete(id)
    };
}
