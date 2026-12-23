"""Local, offline Playwright smoke test. Run from repo root with PYTHONPATH=."""

import json
from io import BytesIO
from zipfile import ZipFile
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import urlsplit
from unittest.mock import patch

from flask import Flask
from PIL import Image
from playwright.sync_api import expect, sync_playwright

from backend.features.tpb import covers
from backend.internals.db import close_db, get_db, set_db_location, setup_db
from backend.internals.settings import Settings
from frontend.api import api
from frontend.ui import ui


def check_header(s):
    """Series header, its menus and the native issue menu."""
    page, width = s.page, s.width
    series_header_metrics = None  # Measured on mobile only.
    assert page.locator('#volume-issues').is_visible()
    assert page.eval_on_selector('#volume-content', 'el => getComputedStyle(el).overflowY') == (
        'visible' if width <= 720 else 'auto')
    assert page.locator('#issues-list tr[data-id="1"]').is_visible()
    assert page.eval_on_selector('#issues-list tr[data-id="3"]', 'el => getComputedStyle(el).display') == 'grid'
    # The new series header contains all original actions, without a second
    # gray toolbar. The three primary actions and More fit on mobile.
    header = page.locator('header')
    assert 'viewport-fit=cover' in page.locator('meta[name="viewport"]').get_attribute('content')
    assert page.locator('html').evaluate("el => el.classList.contains('volume-page')"), page.locator('html').get_attribute('class')
    if width <= 720:
        assert header.evaluate("el => getComputedStyle(el).position") == 'fixed', header.evaluate("el => getComputedStyle(el).position")
    assert page.locator('main > .tool-bar-container').count() == 0
    assert header.evaluate('el => el.scrollWidth <= el.clientWidth')
    for button_id, label in [
        ('refresh-button', 'Refresh & Scan'), ('autosearch-button', 'Search Monitored'),
        ('manualsearch-button', 'Manual Search')
    ]:
        expect(header.locator('#' + button_id)).to_be_visible()
        expect(header.locator('#' + button_id)).to_have_text(label)
    if width <= 720:
        # Measure the rendered navigation glyph and logo, not just the button boxes.
        series_header_metrics = header.evaluate("""el => {
            const rect = selector => el.querySelector(selector).getBoundingClientRect()
            return {
                height: el.getBoundingClientRect().height,
                nav_icon: rect('#toggle-nav img').width,
                logo: rect('.menu-title-container > a img').width,
            }
        }""")
        assert series_header_metrics['height'] == 65
        for button_id in ('refresh-button', 'autosearch-button', 'manualsearch-button'):
            button = header.locator('#' + button_id)
            assert button.bounding_box()['height'] >= 44
            assert button.locator('img').bounding_box()['width'] == 20
            assert button.evaluate('el => el.scrollWidth <= el.clientWidth')
        assert header.locator('#volume-more-menu summary').bounding_box()['height'] >= 44
    more = header.locator('#volume-more-menu summary')
    more.click()
    menu = header.locator('.volume-more-content')
    for button_id, label in [
        ('rename-button', 'Preview Rename'), ('convert-button', 'Preview Convert'),
        ('manage-button', 'Manage Issues'), ('files-button', 'General Files'),
        ('edit-button', 'Edit'), ('delete-button', 'Delete')
    ]:
        expect(menu.locator('#' + button_id)).to_be_visible()
        expect(menu.locator('#' + button_id)).to_have_text(label)
    assert menu.evaluate('el => el.getBoundingClientRect().left >= 0 && el.getBoundingClientRect().right <= innerWidth')
    page.keyboard.press('Escape')
    expect(menu).not_to_be_visible()
    more.click()
    menu.locator('#files-button').click()
    expect(page.locator('#files-window')).to_be_visible()
    expect(menu).not_to_be_visible()
    page.keyboard.press('Escape')
    more.click()
    menu.locator('#delete-button').click()
    expect(page.locator('#delete-window')).to_be_visible()
    expect(menu).not_to_be_visible()
    page.keyboard.press('Escape')
    more.click()
    page.locator('.volume-title-monitored h2').click()
    expect(menu).not_to_be_visible()
    native = page.locator('#issues-list tr[data-id="3"]')
    native.locator('.issue-menu summary').click()
    assert native.get_by_role('button', name='Manually search for this issue').is_visible()
    page.keyboard.press('Escape')
    assert not native.get_by_role('button', name='Manually search for this issue').is_visible()
    s.header, s.more, s.menu, s.native, s.series_header_metrics = header, more, menu, native, series_header_metrics


def check_manual_tpb(s):
    """Create, reorder and unfold a multi-series TPB."""
    page = s.page
    page.click('#tpb-new')
    page.fill('#tpb-title', 'Crossroads')
    page.select_option('#tpb-issue', '501')
    page.click('#tpb-add')
    page.select_option('#tpb-series', '2')
    page.click('#tpb-add')
    page.click('#tpb-submit')
    page.get_by_text('2 / 2 owned', exact=False).wait_for()
    assert page.eval_on_selector('#tpb-panel', 'p => p.scrollWidth <= p.clientWidth')
    page.click('#tpb-submit')
    page.locator('#tpb-books > article .tpb-menu summary').click()
    page.get_by_role('button', name='Edit', exact=True).click()
    page.get_by_role('button', name='Up Action Comics', exact=False).click()
    page.click('#tpb-submit')
    page.get_by_text('Save TPB', exact=True).wait_for()
    page.click('#tpb-submit')
    card = page.locator('#tpb-books > article').filter(has_text='Crossroads')
    card.wait_for()
    assert not page.locator('#issues-list tr[data-id="1"]').is_visible()
    assert page.locator('#issues-list tr[data-id="3"]').is_visible()
    assert page.locator('#tpb-uncollected').is_visible()
    assert not card.locator('ol').is_visible()
    card.get_by_role('button', name='Show issues in Crossroads').click()
    assert card.locator('ol').is_visible()
    assert 'Action Comics' in card.locator('li').first.inner_text()
    card.get_by_role('button', name='Hide issues in Crossroads').click()
    assert not card.locator('ol').is_visible()
    s.card = card


def check_monitoring(s):
    """Bulk and individual monitoring, including grouped issues."""
    page, client, key, native = s.page, s.client, s.key, s.native
    # Bulk monitoring uses the native volume-scoped operation, including
    # the grouped (hidden) issue, without changing the crossover series.
    def volume_data(volume_id):
        return client.get(f'/api/volumes/{volume_id}?api_key={key}').json['result']

    before_volume = volume_data(1)
    other_volume = volume_data(2)
    flags = page.locator('#issues-list .issue-monitored button')
    expect(page.locator('#unmonitor-all-issues')).to_be_disabled()
    page.click('#monitor-all-issues')
    expect(page.locator('#issue-monitoring-status')).to_have_text('All issues monitored.')
    assert flags.evaluate_all("buttons => buttons.every(b => b.dataset.monitored === 'true')")
    expect(page.locator('#monitor-all-issues')).to_be_disabled()
    assert all(i['monitored'] for i in volume_data(1)['issues'])
    page.click('#unmonitor-all-issues')
    expect(page.locator('#issue-monitoring-status')).to_have_text('All issues unmonitored.')
    assert flags.evaluate_all("buttons => buttons.every(b => b.dataset.monitored === 'false')")
    expect(page.locator('#unmonitor-all-issues')).to_be_disabled()
    assert volume_data(1) == before_volume
    assert volume_data(2) == other_volume
    assert not page.locator('#issues-list tr[data-id="1"]').is_visible()
    # Individual flags still work and immediately enable the bulk action.
    native.locator('.issue-monitored button').click()
    expect(native.locator('.issue-monitored button')).to_have_attribute('data-monitored', 'true')
    expect(page.locator('#unmonitor-all-issues')).to_be_enabled()
    page.click('#unmonitor-all-issues')
    expect(page.locator('#issue-monitoring-status')).to_have_text('All issues unmonitored.')
    assert volume_data(1) == before_volume


def check_map_and_assembly(s):
    """Export, boundaries, import, source check and assembly."""
    page, card = s.page, s.card
    page.locator('#tpb-shelf-menu summary').click()
    with page.expect_download() as exported:
        page.click('#tpb-export')
    portable = json.loads(exported.value.path().read_text())
    assert portable['books'][0]['issues'] == [{'comicvine_id': 502}, {'comicvine_id': 501}]
    page.click('#tpb-boundaries')
    page.wait_for_selector('#tpb-map:not([hidden])')
    assert 'null' not in page.inner_text('#tpb-status')
    page.fill('#tpb-range input[name=bookTitle]', 'Second')
    page.fill('#tpb-range input[name=first]', '1')
    page.fill('#tpb-range input[name=last]', '1')
    page.click('#tpb-range button')
    page.click('#tpb-map-submit')
    page.get_by_role('button', name='Save without assembling').click()
    page.wait_for_selector('#tpb-books > article:nth-child(2)')
    page.set_input_files('#tpb-file', exported.value.path())
    page.click('#tpb-map-submit')
    page.get_by_text('Remove from shelf · Second').wait_for()
    page.get_by_text('Confirm 1 books').click()
    expect(page.locator('#tpb-books > article')).to_have_count(1)
    card.locator('.tpb-menu summary').click()
    page.get_by_role('button', name='Check sources').click()
    page.get_by_text('2 / 2 usable', exact=False).wait_for()
    card.get_by_role('button', name='Assemble', exact=True).click()
    card.get_by_role('link', name='Download TPB').wait_for()
    assert card.locator('.tpb-chevron').count() == 0
    assert card.locator('ol').count() == 0
    assert not page.locator('#issues-list tr[data-id="1"]').is_visible()


def check_disassembly(s):
    """Disassemble the TPB back into issues."""
    page, card = s.page, s.card
    card.locator('.tpb-menu summary').click()
    page.get_by_role('button', name='Disassemble').click()
    page.get_by_text('Disassembled', exact=False).wait_for()
    assert card.locator('.tpb-chevron').count() == 1
    assert card.locator('ol').is_visible()
    assert card.get_by_role('link', name='Download issue').count() == 2
    assert page.eval_on_selector('#tpb-panel', 'p => p.scrollWidth <= p.clientWidth')


def check_isbn_and_cover(s):
    """Add a TPB by ISBN and choose its first cover."""
    page = s.page
    page.click('#tpb-new')
    assert not page.locator('#tpb-map').is_visible()
    page.fill('#tpb-lookup-code', '0-306-40615-2')
    page.get_by_role('button', name='Find by ISBN').click()
    page.get_by_role('button', name='Use this TPB').click()
    assert page.locator('#tpb-title').input_value() == 'Superman: Example Event'
    assert page.locator('#tpb-order li').count() == 2
    page.click('#tpb-submit')
    page.get_by_text('Save TPB', exact=True).click()
    page.wait_for_selector('#tpb-books > article:nth-child(2)')
    event = page.locator('#tpb-books > article').filter(has_text='Superman: Example Event')
    event.locator('.tpb-menu summary').click()
    event.get_by_role('button', name='Find official cover').click()
    event.get_by_role('button', name='Keep existing cover').click()
    assert event.locator('img.tpb-thumbnail').count() == 0
    event.locator('.tpb-menu summary').click()
    event.get_by_role('button', name='Find official cover').click()
    event.get_by_role('button', name='Use this cover').click()
    event.get_by_role('img', name='Superman: Example Event cover').wait_for()
    event.get_by_role('button', name='Assemble', exact=True).click()
    event.get_by_role('link', name='Download TPB').wait_for()
    assert page.eval_on_selector('#tpb-panel', 'p => p.scrollWidth <= p.clientWidth')
    assert event.locator('.tpb-chevron').count() == 0
    assert event.locator('ol').count() == 0
    assert page.locator('#issues-list tr[data-id="3"]').is_visible()
    assert not page.locator('#issues-list tr[data-id="1"]').is_visible()
    assert page.locator('#volume-issues').is_visible()
    s.event = event


def check_cover_replacement(s):
    """Replace, upload and bulk-review covers."""
    page, event, card, im = s.page, s.event, s.card, s.im
    # Select a different cover after assembly, without disassembling.
    old_src = event.locator('img.tpb-thumbnail').get_attribute('src')
    art = BytesIO()
    im.paste('maroon', (0, 0, 300, 900))
    im.save(art, 'PNG')
    s.cover = covers.inspect_image(art.getvalue())
    event.locator('.tpb-menu summary').click()
    event.get_by_role('button', name='Find official cover').click()
    event.get_by_role('button', name='Use this cover').click()
    page.wait_for_function("old => [...document.querySelectorAll('#tpb-books img.tpb-thumbnail')].some(i => i.alt === 'Superman: Example Event cover' && i.getAttribute('src') !== old)", arg=old_src)
    event.get_by_role('link', name='Download TPB').wait_for()
    assert event.locator('.tpb-chevron').count() == 0
    # The user's own image follows the same preview-then-approve flow.
    own = BytesIO()
    picture = Image.new('RGB', (600, 900), 'navy')
    picture.paste('gold', (0, 0, 600, 300))  # A flat colour is refused as a placeholder.
    picture.save(own, 'PNG')
    im_src = event.locator('img.tpb-thumbnail').get_attribute('src')
    event.locator('.tpb-menu summary').click()
    event.get_by_role('button', name='Find official cover').click()
    event.locator('.tpb-cover-review input[type=file]').set_input_files(
        files=[dict(name='own.png', mimeType='image/png', buffer=own.getvalue())])
    event.get_by_text('Your image').wait_for()
    event.get_by_role('button', name='Use this cover').click()
    page.wait_for_function("old => [...document.querySelectorAll('#tpb-books img.tpb-thumbnail')].some(i => i.alt === 'Superman: Example Event cover' && i.getAttribute('src') !== old)", arg=im_src)
    old_src_after_upload = event.locator('img.tpb-thumbnail').get_attribute('src')
    event.get_by_role('link', name='Download TPB').wait_for()
    # Bulk review finds the missing ISBN by title; never replaces an existing cover.
    page.locator('#tpb-shelf-menu summary').click()
    page.get_by_role('button', name='Find all missing covers').click()
    card.get_by_text('Cover review 1 / 1', exact=True).wait_for()
    card.get_by_role('button', name='Use this cover').click()
    card.get_by_role('img', name='Crossroads cover').wait_for()
    assert event.locator('img.tpb-thumbnail').get_attribute('src') == old_src_after_upload
    assert page.eval_on_selector('#tpb-panel', 'p => p.scrollWidth <= p.clientWidth')


def check_progress_updates(s):
    """Job progress keeps the card and image connected."""
    page, event = s.page, s.event
    # Repeated progress updates keep the card and the existing image connected.
    page.evaluate("""() => {
        const card = [...document.querySelectorAll('#tpb-books > article')]
            .find(a => a.textContent.includes('Superman: Example Event'));
        window.oldCard = card;
        window.oldThumb = card.querySelector('img.tpb-thumbnail');
    }""")
    s.simulated_job = dict(action='cover', status='running', total=3, checks=[], error=None)
    page.evaluate("window.dispatchEvent(new Event('kapowarr:issues-updated'))")
    page.wait_for_function("document.querySelector('.tpb-job-state')?.textContent.includes('2/3')", timeout=8000)
    assert page.evaluate("oldCard.isConnected && oldThumb.isConnected && oldCard.querySelector('img.tpb-thumbnail') === oldThumb")
    assert not page.locator('#issues-list tr[data-id="1"]').is_visible()
    s.simulated_job = None
    page.evaluate("window.dispatchEvent(new Event('kapowarr:issues-updated'))")
    event.get_by_role('link', name='Download TPB').wait_for()
    assert page.evaluate("oldThumb.isConnected")


def check_finalize(s):
    """Review and remove a duplicate individual copy."""
    page, event, root, app = s.page, s.event, s.root, s.app
    # A reimported crossover variant stays intact until the user approves
    # that exact file, then it disappears without reassembling the TPB.
    alternate = root / 'Action Comics' / '1.cbz'
    art = BytesIO()
    Image.new('RGB', (4, 4), 'red').save(art, 'PNG')
    with ZipFile(alternate, 'w') as z:
        z.writestr('page.png', art.getvalue())
    with app.app_context():
        db = get_db()
        db.execute('INSERT INTO files(filepath,size) VALUES (?,?)',
                   (str(alternate), alternate.stat().st_size))
        db.execute('INSERT INTO issues_files VALUES (?,2,0)', (db.lastrowid,))
        db.connection.commit()
    page.reload()
    finalizer = event.get_by_role('button', name='Finalize TPB')
    finalizer.wait_for()
    finalizer.click()
    review = event.get_by_role('region', name='Finalize TPB review')
    check = review.get_by_role('checkbox', name='Permanently delete individual copy of Action Comics (2023) #1')
    expect(check).to_be_visible()
    expect(check).not_to_be_checked()
    expect(review.get_by_role('button',name='Remove selected copies')).to_be_disabled()
    assert alternate.exists()
    review.get_by_role('button', name='Cancel').click()
    expect(review).not_to_be_visible()
    assert alternate.exists()
    # An unreadable source still needs a separate, deliberate confirmation.
    alternate.write_bytes(b'unsupported archive')
    finalizer.click()
    check = review.get_by_role('checkbox', name='I understand the unreadable copy may contain different pages; permanently delete Action Comics (2023) #1')
    expect(check).to_be_visible()
    expect(check).not_to_be_checked()
    expect(review.get_by_role('button',name='Remove selected copies')).to_be_disabled()
    assert review.get_by_text('Invalid comic archive signature',exact=False).is_visible()
    check.check()
    expect(review.get_by_role('button',name='Remove selected copies')).to_be_enabled()
    review.get_by_role('button',name='Remove selected copies').click()
    notice = event.get_by_text('Finalized · no duplicate individual files remain')
    expect(notice).to_be_visible()
    assert not alternate.exists()
    assert event.get_by_role('link', name='Download TPB').is_visible()
    expect(notice).not_to_be_visible(timeout=10000)
    expect(event.get_by_text('Assembled', exact=True)).to_be_visible()
    page.reload()
    expect(event.get_by_role('link', name='Download TPB')).to_be_visible()
    expect(notice).not_to_be_visible()


def check_search_and_sort(s):
    """Search missing issues and sort the issue list."""
    page, client, key, manual_searches, requested_searches = s.page, s.client, s.key, s.manual_searches, s.requested_searches
    # Test the native search button using exact resolved issue identities only.
    missing = dict(title='Uncollected crossover', issues=[
        {'comicvine_id': 501}, {'comicvine_id': 504}])
    response = client.post('/api/volumes/1/tpbs?api_key=' + key, json=missing)
    assert response.status_code == 201, response.data
    response.close()
    page.reload()
    crossover = page.locator('#tpb-books > article').filter(has_text='Uncollected crossover')
    crossover.wait_for()
    assert crossover.locator('.tpb-cover-slot').is_visible()
    assert crossover.locator('.tpb-cover-slot').bounding_box()['width'] >= 88
    crossover.get_by_role('button', name='Show issues in Uncollected crossover').click()
    crossover.locator('li').filter(has_text='Action Comics').locator('.tpb-menu summary').click()
    crossover.get_by_role('button', name='Manual search Action Comics (2023) #2').click()
    page.get_by_text('No matching results.', exact=True).wait_for()
    assert manual_searches == ['/api/issues/4/manualsearch']
    page.keyboard.press('Escape')
    crossover.get_by_role('button', name='Search Action Comics (2023) #2', exact=True).click()
    page.get_by_text('Issue search queued · Action Comics (2023) #2', exact=True).wait_for()
    assert requested_searches == [{'cmd': 'auto_search_issue', 'volume_id': 2, 'issue_id': 4, 'explicit': True}]
    expect(crossover.get_by_role('button', name='Search Action Comics (2023) #2', exact=True)).to_be_disabled()
    crossover.get_by_role('button', name='Search missing issues').click()
    page.get_by_text('0 issue searches queued', exact=False).wait_for()
    assert len(requested_searches) == 1
    assert page.eval_on_selector('#volume-issues', 'el => el.scrollWidth <= el.clientWidth')
    assert page.eval_on_selector('#tpb-panel', 'el => el.scrollWidth <= el.clientWidth')
    page.locator('#tpb-shelf-menu summary').click()
    assert page.get_by_role('button', name='Discover TPBs now').count() == 0
    page.locator('#tpb-shelf-menu summary').click()
    page.select_option('#issue-sort', 'asc')
    numbers = page.locator('#issues-list tr').evaluate_all("rows => rows.map(r => Number(r.dataset.issueSort))")
    assert numbers == sorted(numbers)
    page.select_option('#issue-sort', 'desc')
    numbers = page.locator('#issues-list tr').evaluate_all("rows => rows.map(r => Number(r.dataset.issueSort))")
    assert numbers == sorted(numbers, reverse=True)


def check_extra_issues(s):
    """Review imported extra issues."""
    page, client, key, requested_searches = s.page, s.client, s.key, s.requested_searches
    # Previously imported missing_extras must now be real review rows.
    endpoint = '/api/volumes/1/tpbs/boundaries?api_key=' + key
    data = client.get(endpoint).json['result']
    data['books'].append(dict(title='Imported extra issues', issue_range=[2,2],
                              missing_extras=['Action Comics (2023) #1', 'Action Comics (2022) #2']))
    token = client.post(endpoint, json=data).json['result']['token']
    response = client.put(endpoint, json={'map':data, 'token':token})
    assert response.status_code == 200, response.data
    response.close()
    page.reload()
    extra = page.locator('#tpb-books > article').filter(has_text='Imported extra issues')
    extra.get_by_text('1 / 3 owned').wait_for()
    assert extra.get_by_role('button', name='Assemble', exact=True).count() == 0
    extra.get_by_role('button', name='Show issues in Imported extra issues').click()
    assert extra.locator('ol li').count() == 3
    assert 'Owned' in extra.locator('ol li').nth(1).inner_text()
    page.once('dialog', lambda dialog: dialog.accept('1'))
    extra.get_by_role('button', name='Find issue Action Comics (2022) #2').click()
    page.get_by_text('Issue search already in progress · confirm the extra issues and reading order.', exact=True).wait_for()
    assert '/volumes/1' in page.url
    expect(extra.get_by_role('button', name='Search Action Comics (2023) #2', exact=True)).to_be_visible()
    assert len(requested_searches) == 1  # existing native task is not duplicated
    extra.get_by_role('button', name='Review extra issues').click()
    expect(page.locator('#tpb-form')).to_be_visible()
    expect(page.locator('#tpb-order li')).to_have_count(3)
    page.get_by_role('button', name='Up Action Comics (2023) #1').click()
    page.click('#tpb-submit')
    page.get_by_text('Save TPB', exact=True).click()
    extra.get_by_text('1 / 3 owned').wait_for()
    # Ownership text was already identical before the asynchronous save.
    # Wait for the refreshed card to confirm the boundary review was saved.
    expect(extra.get_by_role('button', name='Review extra issues')).to_have_count(0)


def check_future_edition(s):
    """An edition keeps issues that are not catalogued yet."""
    page, future_product = s.page, s.future_product
    # An exact hardcover ISBN must retain every known and not-yet-cataloged issue.
    page.click('#tpb-new')
    page.fill('#tpb-lookup-code', future_product['isbn'])
    page.get_by_role('button', name='Find by ISBN').click()
    page.get_by_role('button', name='Use this TPB').click()
    expect(page.locator('#tpb-order li')).to_have_count(2)
    pending = page.get_by_role('textbox',name='Additional upcoming issues, one per line')
    expect(pending).to_have_value('Superman (2023) #3\nSuperman (2023) #4\nSuperman (2023) #5\nSuperman Annual (2027) #1')
    page.click('#tpb-submit')
    expect(page.locator('#tpb-review').get_by_text('1 / 6 owned')).to_be_visible()
    expect(page.locator('#tpb-review').get_by_text('Superman (2023) #3',exact=True)).not_to_be_visible()
    page.locator('#tpb-review summary').click()
    expect(page.locator('#tpb-review').get_by_text('Superman (2023) #3',exact=True)).to_be_visible()
    expect(page.locator('#tpb-review').get_by_text('Ready to assemble',exact=True)).not_to_be_visible()
    page.get_by_text('Save TPB',exact=True).click()
    future = page.locator('#tpb-books > article').filter(has_text='Future Event')
    expect(future.get_by_text('1 / 6 owned')).to_be_visible()
    expect(future.get_by_role('button',name='Assemble',exact=True)).not_to_be_visible()
    future.get_by_role('button',name='Show issues in Future Event').click()
    expect(future.get_by_text('Superman Annual (2027) #1',exact=True)).to_be_visible()


def check_viewport_and_theme(s):
    """Changing viewport height and dark mode."""
    page, width, header, more, menu, errors = s.page, s.width, s.header, s.more, s.menu, s.errors
    # Simulate the browser chrome changing the visible viewport height.
    if width <= 720:
        page.set_viewport_size({'width': width, 'height': 700})
        page.evaluate('window.scrollTo(0, document.scrollingElement.scrollHeight)')
        assert page.evaluate('window.scrollY') > 0
        assert abs(page.eval_on_selector('header', 'el => el.getBoundingClientRect().top')) < 2, header.evaluate("""el => ({
            position: getComputedStyle(el).position, rect: el.getBoundingClientRect().toJSON(),
            classes: document.documentElement.className, scrollY: window.scrollY,
            viewport: innerHeight, body: document.body.getBoundingClientRect().toJSON()
        })""")
        assert page.locator('main > .tool-bar-container').count() == 0
        assert header.locator('#refresh-button').is_visible()
        more.click()
        expect(menu).to_be_visible()
        page.keyboard.press('Escape')
        page.set_viewport_size({'width': width, 'height': 844})
        page.evaluate('window.scrollTo(0, 0)')
    # Dark mode remains themed without changing cover colors.
    page.evaluate("document.documentElement.classList.add('dark-mode')")
    assert page.eval_on_selector('#tpb-panel', 'el => el.scrollWidth <= el.clientWidth')
    assert not errors, errors


def check_library_header(s):
    """The library header matches the series header."""
    page, width, series_header_metrics = s.page, s.width, s.series_header_metrics
    # Library keeps the native search and gray toolbar, but has the same
    # edge-to-edge yellow header and safe-area viewport.
    page.goto('http://fixture.test/')
    expect(page.locator('#search-container')).to_be_visible()
    expect(page.locator('main .tool-bar-container')).to_be_visible()
    assert 'viewport-fit=cover' in page.locator('meta[name="viewport"]').get_attribute('content')
    assert page.locator('html').evaluate("el => el.classList.contains('edge-header-page')")
    assert page.locator('header').evaluate("el => getComputedStyle(el).backgroundColor") == 'rgb(235, 199, 0)'
    assert page.locator('header').evaluate('el => el.scrollWidth <= el.clientWidth')
    if width <= 720:
        library_header = page.locator('header')
        assert library_header.evaluate("el => getComputedStyle(el).position") == 'fixed'
        assert library_header.bounding_box()['y'] == 0
        assert library_header.bounding_box()['height'] == series_header_metrics['height']
        assert abs(library_header.locator('#toggle-nav img').bounding_box()['width'] - series_header_metrics['nav_icon']) < 1
        assert abs(library_header.locator('.menu-title-container > a img').bounding_box()['width'] - series_header_metrics['logo']) < 1
        assert abs(page.locator('main .tool-bar-container').bounding_box()['y'] - library_header.bounding_box()['height']) < 2


def smoke(browser, width):
    s = SimpleNamespace(width=width, simulated_job=None)
    with TemporaryDirectory() as tmp:
        set_db_location(tmp)
        root = Path(tmp).resolve() / 'comics'
        root.mkdir()
        frontend = Path('frontend').resolve()
        app = Flask(__name__, template_folder=str(frontend / 'templates'),
                    static_folder=str(frontend / 'static'))
        app.register_blueprint(api, url_prefix='/api')
        app.register_blueprint(ui)
        app.teardown_appcontext(close_db)
        app.testing = True
        with app.app_context():
            setup_db()
            key = Settings().sv.api_key
            db = get_db()
            db.execute('INSERT INTO root_folders VALUES (1, ?)', (str(root),))
            for i, title in enumerate(['Superman', 'Action Comics'], 1):
                folder = root / title
                folder.mkdir()
                path = folder / '1.cbz'
                image = BytesIO()
                Image.new('RGB', (4, 4), (i, 0, 0)).save(image, 'PNG')
                with ZipFile(path, 'w') as z:
                    z.writestr('page.png', image.getvalue())
                db.execute("""INSERT INTO volumes
                    (id, title, year, comicvine_id, root_folder, folder)
                    VALUES (?, ?, 2023, ?, 1, ?)""", (i, title, i, str(folder)))
                db.execute("""INSERT INTO issues
                    (id, comicvine_id, volume_id, issue_number,
                     calculated_issue_number, monitored)
                    VALUES (?, ?, ?, '1', 1, 0)""", (i, 500 + i, i))
                db.execute('INSERT INTO files VALUES (?, ?, 7)', (i, str(path)))
                db.execute('INSERT INTO issues_files VALUES (?, ?, 0)', (i, i))

            db.execute("""INSERT INTO issues
                (id, comicvine_id, volume_id, issue_number, calculated_issue_number, monitored)
                VALUES (3, 503, 1, '2', 2, 0), (4, 504, 2, '2', 2, 1)""")

            db.execute('UPDATE volumes SET monitored=1 WHERE id=2')

        client = app.test_client()

        product = dict(title='Superman: Example Event', isbn='9780306406157', publisher='DC Comics',
                       edition='paperback', published='2024-03-19', distributor=True,
                       contents=['Superman (2023) #1 and Action Comics (2023) #1'],
                       source='https://prhcomics.com/book/?isbn=9780306406157')
        cross_product = dict(product, title='Superman: Crossroads', isbn='9781779523235',
                             source='https://prhcomics.com/book/?isbn=9781779523235')
        discovered = dict(product, title='Superman: New Crossover', isbn='9781779525048',
                          contents=['Superman (2023) #2 and Action Comics (2023) #1-2'])
        future_product = dict(product, title='Superman Vol. 3: Future Event', isbn='9781799516019',
                              edition='hardcover', published='2027-06-29',
                              contents=['Superman #1-5 and Superman 2027 Annual'])
        art = BytesIO()
        im = Image.new('RGB', (600, 900), 'white')
        im.paste('navy', (0, 0, 300, 900))
        im.save(art, 'PNG')
        s.cover = covers.inspect_image(art.getvalue())

        requested_searches = []
        manual_searches = []
        polls = 0
        initial_volume = None
        initial_shelf_requested = False

        def handle(route):
            nonlocal polls, initial_volume, initial_shelf_requested
            req = route.request
            url = urlsplit(req.url)
            if url.hostname != 'fixture.test' or (url.path.endswith('/cover') and '/tpbs/' not in url.path):
                return route.abort()
            # Sequential fetching would leave this initial series request held.
            if req.method == 'GET' and url.path == '/api/volumes/1' and not initial_shelf_requested:
                initial_volume = route
                return
            if req.method == 'GET' and url.path == '/api/volumes/1/tpbs' and not initial_shelf_requested:
                initial_shelf_requested = True
                if initial_volume is not None:
                    waiting, initial_volume = initial_volume, None
                    handle(waiting)
            if url.path == '/api/issues/4/manualsearch':
                manual_searches.append(url.path)
                return route.fulfill(json={'result': []})
            if url.path == '/api/system/tasks' and req.method == 'POST':
                requested_searches.append(json.loads(req.post_data))
                return route.fulfill(json={'result': len(requested_searches)})
            if url.path == '/api/system/tasks' and requested_searches:
                return route.fulfill(json={'result': [
                    dict(action=t['cmd'], volume_id=t['volume_id'], issue_id=t['issue_id'], message='')
                    for t in requested_searches]})
            if url.path in ('/api/system/status', '/api/system/tasks'):
                return route.fulfill(json={'result': []})
            with patch('backend.features.tpb.catalog.lookup', side_effect=lambda isbn, **kwargs:
                       ([future_product if isbn == future_product['isbn'] else discovered if isbn == discovered['isbn'] else cross_product if isbn == cross_product['isbn'] else product], [])), \
                    patch('backend.features.tpb.covers.discover_isbns', return_value=([cross_product['isbn']], [])), \
                    patch('backend.features.tpb.covers.find', side_effect=lambda isbn, *args:
                          (*s.cover, (cross_product if isbn == cross_product['isbn'] else product)['source'])):
                res = client.open(url.path + '?' + url.query, method=req.method,
                                  data=req.post_data, content_type=req.headers.get('content-type'))
            if s.simulated_job is not None and url.path == '/api/volumes/1/tpbs' and req.method == 'GET':
                data = res.json
                for b in data['result']:
                    if b['title'] == 'Superman: Example Event':
                        b['job'] = dict(s.simulated_job, progress=min(polls, 3))
                polls += 1
                route.fulfill(json=data)
                res.close()
                return
            route.fulfill(status=res.status_code, body=res.data, content_type=res.content_type)
            res.close()

        page = browser.new_page(viewport={'width': width, 'height': 844})
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.route('**/*', handle)
        page.add_init_script("""window.io = () => ({on() {}, connect() {}});
            localStorage.kapowarr = JSON.stringify({api_key: '%s', last_login: Date.now()/1000});
        """ % key)
        page.goto('http://fixture.test/volumes/1')
        page.get_by_text('No TPBs yet.', exact=True).wait_for()
        assert initial_shelf_requested

        vars(s).update(page=page, app=app, client=client, key=key, root=root, errors=errors,
                       im=im, future_product=future_product, manual_searches=manual_searches,
                       requested_searches=requested_searches)
        # One browser session: each step starts from what the previous one left.
        for step in (check_header,
                     check_manual_tpb,
                     check_monitoring,
                     check_map_and_assembly,
                     check_disassembly,
                     check_isbn_and_cover,
                     check_cover_replacement,
                     check_progress_updates,
                     check_finalize,
                     check_search_and_sort,
                     check_extra_issues,
                     check_future_edition,
                     check_viewport_and_theme,
                     check_library_header):
            step(s)
        print('Passed', width)
        page.close()


if __name__ == '__main__':
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch(executable_path=which('google-chrome') or which('chromium'))
        for viewport in (390, 1280):
            smoke(chromium, viewport)
        chromium.close()
