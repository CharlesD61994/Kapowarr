function fillSettings(api_key) {
	fetchAPI('/settings', api_key)
	.then(json => {
		document.querySelector('#date-type-input').value = json.result.date_type;
        document.querySelector('#wednesday-refresh').checked = json.result.wednesday_refresh;
        document.querySelector('#komga-enabled').checked = json.result.komga_sync_enabled;
        document.querySelector('#komga-url').value = json.result.komga_base_url || '';
        document.querySelector('#komga-key').value = json.result.komga_api_key || '';
        document.querySelector('#komga-library').value = json.result.komga_library || '';
        document.querySelector('#komga-root').value = json.result.komga_local_root || '/comics';
	});
};

function saveSettings(api_key) {
	document.querySelector("#save-button p").innerText = 'Saving';
	const data = {
		'date_type': document.querySelector('#date-type-input').value,
        'wednesday_refresh': document.querySelector('#wednesday-refresh').checked,
        'komga_sync_enabled': document.querySelector('#komga-enabled').checked,
        'komga_base_url': document.querySelector('#komga-url').value,
        'komga_api_key': document.querySelector('#komga-key').value,
        'komga_library': document.querySelector('#komga-library').value,
        'komga_local_root': document.querySelector('#komga-root').value
	};
	sendAPI('PUT', '/settings', api_key, {}, data)
	.then(response => response.json())
	.then(json => {
		document.querySelector("#save-button p").innerText = 'Saved';
	})
	.catch(e => {
		document.querySelector("#save-button p").innerText = 'Failed';
		console.log(e);
	});
};

// code run on load

usingApiKey()
.then(api_key => {
	fillSettings(api_key);
    document.querySelector('#komga-now').onclick = async () => {
        const status = document.querySelector('#komga-status');
        try {
            await sendAPI('POST', '/system/tasks', api_key, {}, {cmd:'komga_sync'});
            status.textContent = 'Synchronization requested using saved settings. Check system tasks and logs.';
        } catch (_) { status.textContent = 'Could not queue synchronization.'; }
    };
	document.querySelector('#save-button').onclick = e => saveSettings(api_key);
});

