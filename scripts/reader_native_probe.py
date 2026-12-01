"""Exercise the real WebView2 reader and translation bridge in an isolated app."""
import json
import os
from pathlib import Path
from http.server import ThreadingHTTPServer
import threading
import time
import traceback
from uuid import uuid4


def fixture_pdf(path, pages):
    import pymupdf
    with pymupdf.open() as pdf:
        for number in range(1, pages + 1):
            page = pdf.new_page()
            for i, label in enumerate(('Wrist-Based', 'Movement', 'Evidence', 'Recovery', 'Abstract:', 'Activity', 'Timing', 'Results')):
                page.insert_text((45, 45 + 40*i), f'{label} study: sample {path.stem} paragraph {i+1} on page {number}.')
        pdf.save(path)


def run_reader_probe(window, bridge, api, chrome, data):
    report = {"ok": False}
    report_path = Path(os.environ.get("PDFMT_REPORT", data / "reader-test.json"))
    offline = os.environ.get('ORCA_READER_OFFLINE') == '1'
    fixture_server = None
    batch_server = None
    original_dialog = None

    def wait(check, timeout=20, label="condition"):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = check()
            if value:
                return value
            time.sleep(0.12)
        raise RuntimeError("Timed out: " + label)

    def js(script):
        return window.evaluate_js(script)

    def snapshot():
        return js("window.orcaReader.snapshot()")

    def select_paragraph(term, length=100):
        script = """(()=>{const layer=document.querySelector('.reader-page[data-page-number="1"] .textLayer');
            const spans=[...layer.querySelectorAll('span')].filter(s=>s.textContent.trim());
            let start=spans.findIndex(s=>s.textContent.includes(TERM));
            if(start<0)start=spans.findIndex(s=>/[A-Za-z]{4}/.test(s.textContent));let end=start,length=0;
            while(end<spans.length-1&&length<LENGTH){length+=spans[end].textContent.length;end++;}
            const range=document.createRange();range.setStart(spans[start].firstChild,0);range.setEnd(spans[end].firstChild,spans[end].textContent.length);
            const selection=window.getSelection();selection.removeAllRanges();selection.addRange(range);
            layer.dispatchEvent(new MouseEvent('mouseup',{bubbles:true}));return selection.toString();})()"""
        started = time.monotonic()
        selected = js(script.replace("TERM", json.dumps(term)).replace("LENGTH", str(length)))
        wait(lambda: snapshot()["status"] in ("done", "error"), 45, "selection translation")
        current = snapshot()
        assert current["status"] == "done", current
        return {"selected": selected, "translation": current["translation"], "observed_ms": round((time.monotonic() - started) * 1000, 1), **current.get("metrics", {})}

    def capture(name):
        from System import Action
        from System.IO import MemoryStream
        from Microsoft.Web.WebView2.Core import CoreWebView2CapturePreviewImageFormat
        stream = MemoryStream()
        holder = {}
        def begin():
            holder["task"] = window.native.webview.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, stream)
        window.native.Invoke(Action(begin))
        wait(lambda: holder["task"].IsCompleted, label="capture")
        holder["task"].GetAwaiter().GetResult()
        path = report_path.parent / name
        path.write_bytes(bytes(stream.ToArray()))
        stream.Dispose()
        return str(path)

    def dispatch_wheel(delta, modifiers):
        from System import Action
        pos = js("""(()=>{const r=document.getElementById('reader-viewport').getBoundingClientRect();
                 return {x:r.x+r.width*.55,y:r.y+r.height*.45}})()""")
        payload = json.dumps(dict(type='mouseWheel', **pos, deltaX=0, deltaY=delta, modifiers=modifiers))
        holder = {}
        def send():
            holder['task'] = window.native.webview.CoreWebView2.CallDevToolsProtocolMethodAsync('Input.dispatchMouseEvent', payload)
        window.native.Invoke(Action(send))
        wait(lambda: holder['task'].IsCompleted, label='WebView2 wheel delivery')
        holder['task'].GetAwaiter().GetResult()

    try:
        wait(lambda: js("window.__orcaReady === true && window.__orcaReaderReady === true"), 30, "reader initialization")
        if offline:
            from credential_store import CredentialStore
            from engine_diagnostics import FAKE_KEY, TRANSLATION, _FixtureHandler
            assert Path(data).resolve() != (Path(os.environ['LOCALAPPDATA']) / 'ORCA').resolve(), 'Use an isolated PDFMT_DATA_DIR'
            api._startup.api.credentials = CredentialStore('ORCA/credential-test/' + uuid4().hex)
            fixture_dir = Path(data) / ('reader-documents-' + uuid4().hex)
            fixture_dir.mkdir(parents=True)
            first_pdf, second_pdf = fixture_dir / 'Study-A.pdf', fixture_dir / 'Study-B.pdf'
            fixture_pdf(first_pdf, 8)
            fixture_pdf(second_pdf, 7)
            fixture_server = ThreadingHTTPServer(('127.0.0.1', 0), _FixtureHandler)
            fixture_server.daemon_threads = True
            fixture_server.engine = 'openaicompatible'
            fixture_server.records, fixture_server.errors = [], []
            threading.Thread(target=fixture_server.serve_forever, daemon=True).start()
            input_path = str(first_pdf)
        else:
            input_path = os.environ["PDFMT_TEST_INPUT"]
        assert api.select_file(input_path)["ok"]
        original_queue = [f["id"] for f in api.get_state()["files"]]
        selected_engine = 'openaicompatible' if offline else os.environ.get("PDFMT_TEST_ENGINE", "bing")
        js("document.getElementById('engine').value=" + json.dumps(selected_engine) + "; document.getElementById('engine').dispatchEvent(new Event('change')); document.getElementById('lang-in').value='en'; document.getElementById('lang-out').value='zh'")
        report["engine"] = selected_engine
        if selected_engine == "indextranslate":
            js("document.getElementById('settings-button').click()")
            report["no_api_key_required"] = js("document.querySelectorAll('#engine-fields input[type=password]').length===0 && document.getElementById('credential-storage').hidden")
            assert report["no_api_key_required"]
            js("document.getElementById('close-settings').click()")
        if offline:
            settings = {'openai_compatible_base_url': f'http://127.0.0.1:{fixture_server.server_port}/v1', 'openai_compatible_model': 'orca-local-reader', 'openai_compatible_api_key': FAKE_KEY}
            js("for (const [key,value] of Object.entries(" + json.dumps(settings) + ")) {const f=document.getElementById('setting-'+key); f.value=value;f.dispatchEvent(new Event('input',{bubbles:true}));}")
            original_dialog = window.create_file_dialog
            def choose_fixture(_type, *, allow_multiple, file_types):
                assert allow_multiple and file_types
                return [str(first_pdf),str(second_pdf)]
            window.create_file_dialog = choose_fixture
            js("document.getElementById('nav-reader').click();document.getElementById('reader-empty-open').click()")
            wait(lambda: js("document.querySelectorAll('.reader-doc-select').length===2"),label='open both PDFs')
            expected_pages = 8
        else:
            opened = bridge._reader.open_file(input_path)
            assert opened["ok"], opened
            expected_pages = opened['document']['pages']
            js("window.__readerProbeError=null; window.orcaReader.openDocument(" + json.dumps(opened["document"]) + ").catch(e=>window.__readerProbeError=String(e))")
        wait(lambda: js("document.querySelectorAll('.reader-page[data-page-number=\"1\"] .textLayer span').length > 5 && !window.orcaReader.snapshot().rendering"), 40, "PDF rendering and text layer")
        report["page_count"] = snapshot()["pages"]
        assert report["page_count"] == expected_pages
        report["canvas"] = js("(()=>{const c=document.querySelector('.reader-page[data-page-number=\"1\"] canvas'); return {width:c.width,height:c.height,textSpans:document.querySelectorAll('.reader-page[data-page-number=\"1\"] .textLayer span').length}})()")
        assert report["canvas"]["width"] > 100 and report["canvas"]["textSpans"] > 5
        # Select real text-layer nodes; trigger the same mouseup path as the UI.
        first = select_paragraph("Wrist-Based")
        second = select_paragraph("Abstract:", 150)
        repeated = select_paragraph("Wrist-Based")
        report["timings"] = {"first": first, "second": second, "repeated": repeated}
        assert second.get("worker_reused"), second
        assert repeated.get("cache_hit"), repeated
        report["selection"] = repeated["selected"]
        assert len(report["selection"]) > 20
        wait(lambda: snapshot()["status"] in ("done", "error"), 45, "selection translation")
        result = snapshot()
        assert result["status"] == "done", result
        assert any("\u4e00" <= c <= "\u9fff" for c in result["translation"]), result
        report["translation"] = result["translation"]
        if offline:
            assert result['translation'] == TRANSLATION
            assert fixture_server.records and not fixture_server.errors, fixture_server.errors
            assert all(row['path']=='/v1/chat/completions' for row in fixture_server.records)
            report['loopback_requests'] = len(fixture_server.records)
            def zoom():
                return int(js("document.getElementById('reader-zoom-label').textContent").strip('%'))
            before_zoom = zoom()
            dispatch_wheel(-120, 2)
            wait(lambda: zoom() > before_zoom and not snapshot()['rendering'], label='Ctrl+wheel up')
            enlarged = zoom()
            dispatch_wheel(120, 2)
            wait(lambda: zoom() < enlarged and not snapshot()['rendering'], label='Ctrl+wheel down')
            restored_zoom = zoom()
            top = snapshot()['scroll_top']
            dispatch_wheel(140, 0)
            wait(lambda: snapshot()['scroll_top'] > top, label='ordinary wheel scroll')
            assert zoom() == restored_zoom
            report['native_wheel'] = {'before': before_zoom, 'enlarged': enlarged, 'restored': restored_zoom}
            js("document.getElementById('reader-fit').click()")
        report["selection_translated"] = True
        report["queue_unchanged"] = [f["id"] for f in api.get_state()["files"]] == original_queue and api.get_state()["status"] == "idle"
        assert report["queue_unchanged"]
        if js("document.documentElement.dataset.theme") != "light":
            js("document.getElementById('theme-toggle').click()")
        time.sleep(0.3)
        report["light_screenshot"] = capture("reader-light.png")
        js("document.getElementById('theme-toggle').click()")
        time.sleep(0.3)
        report["dark_screenshot"] = capture("reader-dark.png")
        # Real scroll events, with no previous/next buttons. Multiple pages must
        # remain in the document and the page indicator follows the viewport.
        scroll_checks = []
        for page_number in (2, 5):
            js("(()=>{const v=document.getElementById('reader-viewport'),p=document.querySelector('.reader-page[data-page-number=\"" + str(page_number) + "\"]');v.scrollTop+=p.getBoundingClientRect().top-v.getBoundingClientRect().top-20;})()")
            wait(lambda: snapshot()["page"] == page_number and not snapshot()["rendering"], label="continuous scroll to page " + str(page_number))
            current = snapshot()
            assert current["translation"] == repeated["translation"]
            assert current["textLayers"] <= 5 + len(current["selection_pages"]), current
            scroll_checks.append({"page": current["page"], "scroll_top": current["scroll_top"], "rendered_pages": current["rendered_pages"]})
        report["continuous_scroll"] = scroll_checks
        js("(()=>{const v=document.getElementById('reader-viewport'),p=document.querySelector('.reader-page[data-page-number=\"5\"]');v.scrollTop+=Math.max(0,p.clientHeight-v.clientHeight*.55);})()")
        time.sleep(0.35)
        report["continuous_screenshot"] = capture("reader-continuous.png")
        before = snapshot()
        js("document.getElementById('window-floating').click()")
        wait(lambda: chrome.state()["floating"], label="enter floating")
        js("document.getElementById('floating-restore').click()")
        wait(lambda: not chrome.state()["floating"], label="leave floating")
        wait(lambda: not snapshot()["rendering"], label="restore reader rendering")
        report["floating_preserves_reading"] = snapshot()["document_id"] == before["document_id"] and snapshot()["translation"] == before["translation"] and snapshot()["page"] == before["page"]
        assert report["floating_preserves_reading"]
        js("document.getElementById('reader-next').click()")
        wait(lambda: snapshot()["page"] == 6 and not snapshot()["rendering"], label="next page")
        assert snapshot()["translation"] == repeated["translation"], snapshot()
        report["page_navigation"] = True
        window.resize(980, 720)
        time.sleep(0.6)
        report["compact_overflow"] = js("document.documentElement.scrollWidth > window.innerWidth")
        assert not report["compact_overflow"]
        report["compact_screenshot"] = capture("reader-compact.png")
        if offline:
            def click(selector):
                js(f"document.querySelector({json.dumps(selector)}).click()")
            def rendered_page(index, pages, page):
                s = snapshot()
                return (js(f"document.querySelectorAll('.reader-doc-select')[{index}]?.getAttribute('aria-pressed')==='true'")
                        and s['pages']==pages and s['page']==page and page in s['rendered_pages'] and not s['rendering'])
            click('#reader-zoom-in')
            wait(lambda: rendered_page(0,8,6), label='zoom settled')
            time.sleep(.35)
            saved_top = snapshot()['scroll_top']
            zoom_label = js("document.getElementById('reader-zoom-label').textContent")
            click('.reader-doc-row:nth-child(2) .reader-doc-select')
            wait(lambda: rendered_page(1,7,1),label='second PDF opened')
            assert not snapshot()['translation'] and not snapshot()['selection']
            other = select_paragraph('Wrist-Based')
            assert 'Study-B' in other['selected'] and other['translation']==TRANSLATION, other
            click('.reader-doc-select')
            wait(lambda: rendered_page(0,8,6),label='first PDF resumed at its page')
            restored = snapshot()
            assert not restored['translation'] and not restored['selection']
            assert abs(restored['scroll_top'] - saved_top) <= 4, (saved_top, restored['scroll_top'])
            assert js("document.getElementById('reader-zoom-label').textContent") == zoom_label
            report['document_switch'] = {'page':6, 'restored_scroll':restored['scroll_top'],'zoom':zoom_label,'selection_cleared':True}
            before_split = js("document.getElementById('reader-source-pane').offsetHeight")
            js("document.getElementById('reader-splitter').dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowUp',bubbles:true}))")
            assert js("document.getElementById('reader-source-pane').offsetHeight") < before_split
            report['splitter_resizes'] = True
            js("for(let i=0;i<9;i++)document.getElementById('reader-font-increase').click()")
            wait(lambda: api.get_bootstrap()['preferences'].get('reader_font_size')==28,label='font preference saved')
            assert js("document.getElementById('reader-font-increase').disabled && getComputedStyle(document.getElementById('reader-translation')).fontSize==='28px'")
            js("for(let i=0;i<9;i++)document.getElementById('reader-font-decrease').click()")
            wait(lambda: api.get_bootstrap()['preferences'].get('reader_font_size')==14,label='minimum font saved')
            assert js("document.getElementById('reader-font-decrease').disabled && getComputedStyle(document.getElementById('reader-translation')).fontSize==='14px'")
            report['font_bounds_persist'] = True
            click('.reader-doc-row:nth-child(2) .reader-doc-close')
            wait(lambda: js("document.querySelectorAll('.reader-doc-select').length===1"),label='closed inactive PDF')
            assert snapshot()['document_id']==restored['document_id']
            report['closed_inactive'] = True
            from scripts.recovery_acceptance import Fixture, make_pdf
            import pymupdf
            batch_pdf = fixture_dir / 'Batch.pdf'
            make_pdf(batch_pdf)
            batch_server = ThreadingHTTPServer(('127.0.0.1', 0), Fixture)
            batch_server.daemon_threads = True
            batch_server.key = FAKE_KEY
            batch_server.lock = threading.Lock()
            batch_server.gate = fixture_dir / 'batch-request'
            batch_server.release = threading.Event()
            batch_server.requests = []
            batch_server.limit = 1
            threading.Thread(target=batch_server.serve_forever, daemon=True).start()
            def change(field, value):
                js(f"""(()=>{{const e=document.getElementById({json.dumps(field)});
                     e.value={json.dumps(value)};e.dispatchEvent(new Event('change',{{bubbles:true}}));}})()""")
            def set_fields(values):
                js("for (const [key,value] of Object.entries(" + json.dumps(values) + ")) {const f=document.getElementById('setting-'+key); f.value=value;f.dispatchEvent(new Event('input',{bubbles:true}));}")
            click('#nav-workspace')
            assert api.select_file(str(batch_pdf))['ok']
            click('#settings-button')
            change('engine', 'dify')
            batch_url = f'http://127.0.0.1:{batch_server.server_port}/v1/workflows/run'
            set_fields({'dify_url': batch_url, 'dify_apikey': FAKE_KEY})
            click('#apply-settings')
            wait(lambda: js("!document.getElementById('settings-dialog').open"),label='batch engine applied')
            click('input[name="output"][value="mono"]')
            change('page-mode', 'all')
            options = js("options()")
            assert (options['engine'],options['engine_settings']['dify_url'],options['lang_in'],options['lang_out'])==('dify',batch_url,'en','zh')
            click('#translate-button')
            wait(batch_server.gate.exists, 120, 'batch loopback gate')
            task = api.get_state()['task']
            assert (task['engine'],task['lang_in'],task['lang_out']) == ('dify','en','zh')
            click('#nav-reader')
            click('#settings-button')
            assert js("document.getElementById('settings-dialog').open")
            change('engine','openaicompatible')
            set_fields(settings)
            click('#apply-settings')
            wait(lambda: js("!document.getElementById('settings-dialog').open"),label='concurrent reader engine applied')
            for field in ('reader-lang-in','reader-lang-out'):
                assert js(f"!document.getElementById('{field}').disabled")
            change('reader-lang-in','de')
            change('reader-lang-out','fr')
            reader = js('window.orcaReaderHost.options()')
            assert (reader['engine'],reader['engine_settings']['openai_compatible_base_url'],reader['lang_in'],reader['lang_out']) == ('openaicompatible',settings['openai_compatible_base_url'],'de','fr')
            js("window.orcaReader.goToPage(1);")
            wait(lambda: rendered_page(0,8,1), label='first reader page while batch busy')
            count = len(fixture_server.records)
            concurrent = select_paragraph('Wrist-Based')
            assert concurrent['translation']==TRANSLATION and len(fixture_server.records)>count
            assert api.is_busy() and api.get_state()['task']==task
            assert js("document.getElementById('lang-in').value==='en' && document.getElementById('lang-out').value==='zh'")
            batch_server.release.set()
            wait(lambda: not api.is_busy(), 180, 'batch export')
            final_batch = api.get_state()
            assert final_batch['status']=='done',final_batch.get('error')
            with pymupdf.open(final_batch['files'][0]['results']['mono']) as pdf:
                assert len(pdf)==3 and all('潮汐记录' in ''.join(p.get_text().split()) for p in pdf)
            report['concurrent_translation'] = {'batch_engine':task['engine'],'batch_target':task['lang_out'],
                'reader_engine':reader['engine'],'reader_source':reader['lang_in'],'reader_target':reader['lang_out'],
                'reader_matched_fixture':True,'batch_exported_pages':3}
        js("document.getElementById('reader-close').click()")
        wait(lambda: not snapshot()["document_id"], label="close document")
        report["closed_document"] = True
        report["ok"] = True
    except Exception as exc:
        report["error"] = str(exc)
        report["traceback"] = traceback.format_exc()
        try:
            report["reader_state"] = snapshot()
            report["browser_error"] = js("window.__readerProbeError")
            report["failure_screenshot"] = capture("reader-failed.png")
        except Exception:
            pass
    finally:
        if batch_server:
            batch_server.release.set()
            batch_server.shutdown()
            batch_server.server_close()
        if original_dialog is not None:
            window.create_file_dialog = original_dialog
        if fixture_server:
            fixture_server.shutdown()
            fixture_server.server_close()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        bridge._reader.close()
        api.close()
        window.destroy()
