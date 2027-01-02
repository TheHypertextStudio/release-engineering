"""The shared product pipeline and its canonical caller."""
from pathlib import Path
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / '.github/workflows'


def load(path):
    return yaml.load(path.read_text(), Loader=yaml.BaseLoader)


def needs(job):
    value = job.get('needs', [])
    return [value] if isinstance(value, str) else list(value)


# Two attempts in a row always include one of these, so automatic restarts reach the spare Mac.
SPARE_ATTEMPT = """contains(fromJSON('["2","4","6","8"]'), github.run_attempt)"""


class CallerTemplateTests(unittest.TestCase):
    def setUp(self):
        self.caller = load(ROOT / 'templates/studio.yml')

    def test_caller_triggers_cover_every_event_the_pipeline_handles(self):
        triggers = self.caller['on']
        self.assertEqual(triggers['pull_request']['types'], ['opened', 'synchronize', 'reopened', 'closed'])
        self.assertIn('merge_group', triggers)
        self.assertEqual(triggers['push']['branches'], ['main'])
        self.assertTrue(triggers['schedule'])
        inputs = triggers['workflow_dispatch']['inputs']
        self.assertIn('promote', inputs)
        self.assertIn('evidence', inputs)

    def test_caller_grants_code_scanning_and_attestations(self):
        permissions = self.caller['permissions']
        self.assertEqual(permissions['security-events'], 'write')
        self.assertEqual(permissions['attestations'], 'write')

    def test_caller_only_delegates_to_the_moving_v1_pipeline(self):
        jobs = self.caller['jobs']
        self.assertEqual(list(jobs), ['studio'])
        self.assertEqual(jobs['studio']['uses'], 'TheHypertextStudio/release-engineering/.github/workflows/product.yml@v1')
        self.assertEqual(jobs['studio']['secrets'], 'inherit')
        self.assertNotIn('with', jobs['studio'])


class ProductPipelineTests(unittest.TestCase):
    def setUp(self):
        self.text = (WORKFLOWS / 'product.yml').read_text()
        self.workflow = load(WORKFLOWS / 'product.yml')
        self.jobs = self.workflow['jobs']

    def test_is_reusable_without_product_inputs(self):
        self.assertEqual(self.workflow['on']['workflow_call'].get('inputs', {}), {})

    def test_conformance_runs_first_and_gates_every_other_job(self):
        plan = self.jobs['plan']
        runs = [step.get('run', '') for step in plan['steps']]
        conform = next(i for i, run in enumerate(runs) if ' conform' in run)
        self.assertLess(conform, next(i for i, run in enumerate(runs) if 'studio.plan' in run))
        for name, job in self.jobs.items():
            if name == 'plan':
                continue
            self.assertIn('plan', needs(job), name)

    def test_conformance_job_checks_formatting_and_commits_of_the_change(self):
        plan = self.jobs['plan']
        self.assertIn("github.event.repository.private == false && 'ubuntu-latest'", plan['runs-on'])
        self.assertIn('timeout-minutes', plan)
        product = next(step for step in plan['steps'] if step.get('with', {}).get('path') == 'product')
        # The commit range needs the base commit, which a shallow checkout lacks.
        self.assertEqual(product['with']['fetch-depth'], '0')
        changed = "github.event_name == 'pull_request' || github.event_name == 'merge_group' || github.event_name == 'push'"
        steps = plan['steps']
        toolchain = next(i for i, step in enumerate(steps) if step.get('id') == 'toolchain')
        setup_node = next(
            i for i, step in enumerate(steps) if step.get('uses', '').startswith('actions/setup-node@')
        )
        formatting = next(step for step in steps if 'format --check' in step.get('run', ''))
        formatting_index = steps.index(formatting)
        self.assertLess(toolchain, setup_node)
        self.assertLess(setup_node, formatting_index)
        self.assertEqual(steps[setup_node]['if'], changed)
        self.assertEqual(steps[setup_node]['with']['node-version'], '${{ steps.toolchain.outputs.node }}')
        policy = next(step for step in steps if ' commits' in step.get('run', ''))
        for step in (formatting, policy):
            self.assertEqual(step['if'], changed)
            self.assertEqual(step['working-directory'], 'product')
        runs = [step.get('run', '') for step in steps]
        self.assertLess(runs.index(formatting['run']), next(i for i, run in enumerate(runs) if 'studio.plan' in run))

    def test_every_job_has_a_timeout_and_a_planned_runner(self):
        for name, job in self.jobs.items():
            self.assertIn('timeout-minutes', job, name)
        for label in re.findall(r"'((?:ubuntu|macos|xcode)[\w.-]*)'", self.text):
            self.assertEqual(label, 'ubuntu-latest')
        # The plan names every machine from studio/toolchains.json, so the workflow names no image.
        planned = {'lane': f'${{{{ {SPARE_ATTEMPT} && matrix.spare || matrix.runner }}}}',
                   'candidate': f'${{{{ fromJSON({SPARE_ATTEMPT} && needs.plan.outputs.candidate_spare_runner || needs.plan.outputs.candidate_runner) }}}}',
                   'emulator': '${{ fromJSON(needs.plan.outputs.emulator_runner) }}',
                   'play_app': '${{ fromJSON(needs.plan.outputs.emulator_runner) }}',
                   'promote': '${{ fromJSON(needs.plan.outputs.promote_runner) }}',
                   'installer': '${{ fromJSON(needs.plan.outputs.installer_runner) }}',
                   'health': '${{ fromJSON(needs.plan.outputs.linux_runner) }}',
                   'reconcile': '${{ fromJSON(needs.plan.outputs.linux_runner) }}',
                   'daily': '${{ fromJSON(needs.plan.outputs.linux_runner) }}',
                   'dropped': '${{ fromJSON(needs.plan.outputs.linux_runner) }}',
                   'diagnose': '${{ fromJSON(needs.plan.outputs.linux_runner) }}',
                   'tracks': '${{ fromJSON(needs.plan.outputs.linux_runner) }}'}
        for name, runs_on in planned.items():
            self.assertEqual(self.jobs[name]['runs-on'], runs_on, name)
        for name in ('linux_runner', 'emulator_runner', 'mac_runner', 'candidate_runner', 'candidate_spare_runner',
                     'promote_runner', 'installer_runner'):
            self.assertEqual(self.jobs['plan']['outputs'][name], '${{ steps.plan.outputs.%s }}' % name)

    def test_the_jobs_before_a_plan_use_the_pinned_linux_pool(self):
        # The plan job and the summary run before or without a plan, so they carry the pool
        # literal; it must stay equal to the pin the plan reads.
        from studio import toolchains
        pool = json.dumps(toolchains.load()['runners']['linux'], separators=(',', ':'))
        for name in ('plan', 'studio'):
            self.assertIn("fromJSON('%s')" % pool, self.jobs[name]['runs-on'], name)
        plan = next(step for step in self.jobs['plan']['steps'] if 'studio.plan' in step.get('run', ''))
        self.assertEqual(plan['env']['STUDIO_PRIVATE'], '${{ github.event.repository.private }}')
        self.assertEqual(plan['env']['STUDIO_TRUSTED'],
                         "${{ github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository }}")

    def test_only_hosted_only_jobs_name_a_hosted_runner(self):
        # CodeQL runs only for public repositories; private Android emulators use self-hosted linux_x64 KVM.
        hosted = {name for name, job in self.jobs.items() if job['runs-on'] == 'ubuntu-latest'}
        self.assertEqual(hosted, {'codeql'})

    def test_third_party_actions_are_pinned_by_commit(self):
        for action in re.findall(r'uses:\s*([^\s#]+)', self.text):
            if action.startswith('TheHypertextStudio/release-engineering/'):
                self.assertTrue(action.endswith('@v1'), action)
                continue
            if action.startswith('./engine/actions/'):
                # The engine checkout is the run's resolved tooling revision, so its actions are pinned too.
                continue
            self.assertRegex(action, r'@[0-9a-f]{40}$')

    def test_concurrency_cancels_superseded_pull_requests_and_queues_main(self):
        concurrency = self.workflow['concurrency']
        self.assertIn('pull_request.number', concurrency['group'])
        self.assertIn("github.event_name == 'pull_request'", concurrency['cancel-in-progress'])
        self.assertEqual(self.jobs['promote']['concurrency']['cancel-in-progress'], 'false')

    def test_a_merge_queue_entry_runs_the_lanes_and_never_a_candidate(self):
        # Without these a product with a merge queue can never merge, or merges untested.
        self.assertIn("github.event_name == 'merge_group'", self.jobs['lane']['if'])
        self.assertNotIn('merge_group', self.jobs['candidate']['if'])
        self.assertIn('github.ref', self.workflow['concurrency']['group'])

    def test_closed_pull_requests_run_no_lane(self):
        for name, job in self.jobs.items():
            if name == 'studio':
                continue
            self.assertIn("github.event.action != 'closed'", job.get('if', '') + self.jobs['plan']['if'], name)

    def test_lanes_select_runners_and_toolchains_from_the_plan(self):
        lane = self.jobs['lane']
        self.assertIn('fromJSON(needs.plan.outputs.lanes)', str(lane['strategy']['matrix']))
        # Apple lanes run on the pinned Xcode image. The plan names every other lane's hosted
        # runner, so a kind that needs another architecture never edits this workflow.
        self.assertEqual(lane['runs-on'], f'${{{{ {SPARE_ATTEMPT} && matrix.spare || matrix.runner }}}}')
        # The machine and the Xcode that setup looks for must change on the same attempt.
        self.assertEqual(lane['env']['STUDIO_SPARE_MAC'], f'${{{{ {SPARE_ATTEMPT} && matrix.spare_mac }}}}')
        from studio import plan
        self.assertEqual({plan.LINUX, plan.WINDOWS, *plan.FLATPAK_ARCHITECTURES.values()},
                         {'ubuntu-latest', 'ubuntu-24.04-arm', 'windows-latest'})
        # Windows lanes run ./run and the engine steps through Git Bash.
        self.assertEqual(lane['defaults']['run']['shell'], 'bash')
        dotnet = next(step for step in lane['steps'] if 'actions/setup-dotnet@' in step.get('uses', ''))
        self.assertEqual(dotnet['if'], 'matrix.dotnet')
        self.assertEqual(dotnet['with']['dotnet-version'], '${{ needs.plan.outputs.dotnet }}')
        self.assertEqual(self.jobs['plan']['outputs']['dotnet'], '${{ steps.toolchain.outputs.dotnet }}')
        steps = lane['steps']
        node = next(step for step in steps if 'actions/setup-node@' in step.get('uses', ''))
        self.assertEqual(node['with']['node-version'], '${{ needs.plan.outputs.node }}')
        java = next(step for step in steps if step.get('uses') == './engine/actions/setup-java')
        self.assertEqual(java['with']['java-version'], '${{ needs.plan.outputs.java }}')
        runs = ' '.join(step.get('run', '') for step in steps)
        for command in ('./run setup', './run check', './run build'):
            self.assertIn(command, runs)
        tooling = next(step for step in steps if 'flatpak-builder' in step.get('run', ''))
        # The pool's image carries Flatpak and its job account has no sudo.
        self.assertEqual(tooling['if'], "matrix.flatpak && runner.environment == 'github-hosted'")
        cache = next(step for step in steps if 'actions/cache@' in step.get('uses', ''))
        self.assertIn('runner.arch', cache['with']['key'])

    def test_pool_jobs_reuse_downloaded_tools_through_a_cache_the_pins_name(self):
        for job, before in (('plan', 'format --install'), ('candidate', 'studio.ci_setup')):
            with self.subTest(job=job):
                steps = self.jobs[job]['steps']
                index, cache = next((i, step) for i, step in enumerate(steps) if 'actions/cache@' in step.get('uses', ''))
                self.assertEqual(cache['with']['path'], '~/.cache/hypertext-studio/tools')
                # A new pin must start a new cache; reusing an old one would grow it on every pin change.
                for key in [cache['with']['key'], *cache['with'].get('restore-keys', '').split('\n')]:
                    if key:
                        self.assertTrue(key.endswith("${{ hashFiles('engine/studio/toolchains.json') }}"), key)
                self.assertLess(index, next(i for i, step in enumerate(steps) if before in step.get('run', '')))
        runs = [step.get('run', '') for step in self.jobs['plan']['steps']]
        self.assertLess(next(i for i, run in enumerate(runs) if 'format --install' in run),
                        next(i for i, run in enumerate(runs) if 'format --check' in run))

    def test_android_emulators_run_on_hosted_kvm(self):
        emulator = self.jobs['emulator']
        self.assertEqual(emulator['runs-on'], '${{ fromJSON(needs.plan.outputs.emulator_runner) }}')
        # Private repositories run emulators once per change to main on self-hosted linux_x64 KVM.
        self.assertIn("github.event_name == 'push'", emulator['if'])
        self.assertIn("(github.event_name == 'pull_request' || github.event_name == 'merge_group') && github.event.repository.private == false", emulator['if'])
        self.assertEqual(emulator['strategy']['matrix']['include'], "${{ fromJSON(github.event_name == 'schedule' && "
                         'needs.plan.outputs.daily_emulators || needs.plan.outputs.emulators) }}')
        kvm_step = next(step for step in emulator['steps'] if 'kvm' in step.get('run', '').lower())
        self.assertEqual(kvm_step['if'], "runner.environment == 'github-hosted'")
        cleanup = next(
            (i, step)
            for i, step in enumerate(emulator['steps'])
            if '/usr/share/dotnet' in step.get('run', '')
        )
        self.assertEqual(cleanup[1]['if'], "runner.environment == 'github-hosted'")
        self.assertIn('/opt/hostedtoolcache/CodeQL', cleanup[1]['run'])
        runner_index, runner = next(
            (i, step)
            for i, step in enumerate(emulator['steps'])
            if 'android-emulator-runner@' in step.get('uses', '')
        )
        prebuild_index, prebuild = next(
            (i, step)
            for i, step in enumerate(emulator['steps'])
            if '--build-only' in step.get('run', '')
        )
        self.assertEqual(prebuild['if'], "matrix.api_level != ''")
        self.assertIn('[K]otlinCompileDaemon', prebuild['run'])
        self.assertLess(cleanup[0], prebuild_index)
        self.assertLess(prebuild_index, runner_index)
        self.assertIn('./run connected', runner['with']['script'])
        self.assertIn('--variant', runner['with']['script'])
        # A cold CI emulator often shows a System UI ANR dialog that takes window focus from every test.
        script = runner['with']['script']
        self.assertLess(script.index('hide_error_dialogs 1'), script.index('./run connected'))
        # The action's default 2.5 GB leaves API 35 and 36 emulators too starved to finish a suite.
        self.assertEqual(runner['with']['ram-size'], '4096M')
        self.assertEqual(runner['with']['heap-size'], '1024M')
        self.assertEqual(runner['if'], "matrix.api_level != ''")
        managed = next(step for step in emulator['steps'] if '--device' in step.get('run', ''))
        self.assertEqual(managed['if'], "matrix.device != ''")
        results = next(step for step in emulator['steps'] if 'upload-artifact@' in step.get('uses', ''))
        self.assertEqual(results['if'], 'always()')
        self.assertIn('androidTest-results', results['with']['path'])
        self.assertEqual(results['with']['retention-days'], '1')

    def test_the_launcher_has_focus_before_device_tests(self):
        steps = self.jobs['emulator']['steps']
        runner = next(step for step in steps if 'android-emulator-runner@' in step.get('uses', ''))
        lines = runner['with']['script'].splitlines()
        index = next(i for i, line in enumerate(lines) if 'CLOSE_SYSTEM_DIALOGS' in line)
        self.assertLess(index, next(i for i, line in enumerate(lines) if './run connected' in line))
        dialog = 'mCurrentFocus=Window{1 u0 Application Not Responding: com.google.android.apps.nexuslauncher}'
        home = 'mCurrentFocus=Window{2 u0 com.google.android.apps.nexuslauncher/.NexusLauncherActivity}'
        for clears in (True, False):
            with self.subTest(clears=clears), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                # Going Home twice clears the dialog. The clock moves 25 seconds each time it is read.
                fakes = {'adb': f'''case "$*" in
                    *KEYCODE_HOME) echo >> "{root}/homes";;
                    *dumpsys*) if {str(clears).lower()} && [ $(wc -l < "{root}/homes") -ge 2 ]; then echo "{home}"; else echo "{dialog}"; fi;;
                    esac''', 'sleep': 'exit 0', 'date': f'echo >> "{root}/clock"; echo $(($(wc -l < "{root}/clock") * 25))'}
                for name, body in fakes.items():
                    (root / name).write_text(f'#!/bin/sh\n{body}\n')
                    (root / name).chmod(0o755)
                done = subprocess.run(['sh', '-c', lines[index]], capture_output=True, text=True, timeout=20,
                                      env={**os.environ, 'PATH': f'{root}:{os.environ["PATH"]}'})
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(dialog, done.stdout)
                self.assertEqual(home in done.stdout, clears)

    def test_a_hung_emulator_is_killed_and_the_tests_keep_their_result(self):
        steps = self.jobs['emulator']['steps']
        runner = next(step for step in steps if 'android-emulator-runner@' in step.get('uses', ''))
        line = next(line for line in runner['with']['script'].splitlines() if './run connected' in line)
        for result in (0, 7):
            with self.subTest(result=result), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                for name, body in {'run': f'exit {result}', 'sleep': 'echo "$1" > waited', 'pkill': 'echo "$*" > killed.new; mv killed.new killed'}.items():
                    (root / name).write_text(f'#!/bin/sh\n{body}\n')
                    (root / name).chmod(0o755)
                environment = {**os.environ, 'PATH': f'{root}:{os.environ["PATH"]}'}
                self.assertEqual(subprocess.run(['sh', '-c', line], cwd=root, env=environment).returncode, result)
                for _ in range(100):
                    if (root / 'killed').exists():
                        break
                    time.sleep(0.05)
                self.assertEqual((root / 'waited').read_text(), '60\n')
                self.assertIn('qemu-system', (root / 'killed').read_text())

    def test_candidate_runs_only_after_lanes_on_main_pushes(self):
        candidate = self.jobs['candidate']
        self.assertEqual(candidate['environment'], 'staging')
        self.assertIn("github.event_name == 'push'", candidate['if'])
        self.assertIn("github.ref == 'refs/heads/main'", candidate['if'])
        self.assertTrue({'lane', 'emulator'} <= set(needs(candidate)))
        runs = ' '.join(step.get('run', '') for step in candidate['steps'])
        self.assertIn('--tooling-revision', runs)

    def test_a_candidate_accepts_skipped_lanes_only_when_a_pull_request_passed_them(self):
        # GitHub fails a job whose matrix is empty, so an empty list must skip the lanes instead.
        self.assertIn("needs.plan.outputs.lanes != '[]'", self.jobs['lane']['if'])
        self.assertEqual(self.jobs['plan']['outputs']['passed_run'], '${{ steps.plan.outputs.passed_run }}')
        self.assertIn("(needs.lane.result == 'success' || "
                      "(needs.lane.result == 'skipped' && needs.plan.outputs.passed_run != ''))",
                      self.jobs['candidate']['if'])

    def test_the_plan_knows_the_key_the_lanes_save_their_tools_under(self):
        plan = next(step for step in self.jobs['plan']['steps'] if step.get('id') == 'plan')
        tools = next(step for step in self.jobs['lane']['steps'] if step.get('name') == 'Restore the standard tools')
        pin = plan['env']['STUDIO_TOOLS_PIN']
        self.assertTrue(tools['with']['key'].startswith('studio-tools-'))
        self.assertTrue(tools['with']['key'].endswith('-${{ matrix.kind }}-' + pin), pin)

    def test_promotion_requires_dispatch_and_never_rebuilds(self):
        promote = self.jobs['promote']
        self.assertEqual(promote['environment'], 'production')
        self.assertIn("github.event_name == 'workflow_dispatch'", promote['if'])
        self.assertIn('github.event.inputs.promote', promote['if'])
        runs = ' '.join(step.get('run', '') for step in promote['steps'])
        for forbidden in ('./run build', './run check', 'studio.ci create'):
            self.assertNotIn(forbidden, runs)
        self.assertIn('steps.candidate.outputs.tooling_revision', str(promote['steps']))

    def test_the_live_engine_checks_a_candidate_before_its_own_engine_or_any_credential(self):
        steps = self.jobs['promote']['steps']
        order = {step.get('name'): position for position, step in enumerate(steps)}
        check = steps[order['Validate reviewed policy and toolchain before credentials']]
        self.assertEqual(check['env']['LIVE_ENGINE'], '${{ needs.plan.outputs.tooling_revision }}')
        self.assertIn('--validate-only --live-engine "$LIVE_ENGINE"', check['run'])
        self.assertEqual(steps[order['Restore the candidate implementation']]['with']['fetch-depth'], '0')
        position = order['Validate reviewed policy and toolchain before credentials']
        self.assertLess(order['Install the engine'], position)
        self.assertLess(position, order['Install the exact candidate runtime'])
        self.assertNotIn('secrets.', str(steps[:position + 1]))

    def test_promotion_prepares_apple_tools_only_on_a_mac(self):
        from studio import toolchains
        steps = self.jobs['promote']['steps']
        script = next(step['run'] for step in steps if step.get('name') == 'Prepare the reviewed toolchain')
        program = script.split("<<'PYTHON'\n", 1)[1].rsplit('PYTHON', 1)[0]
        components = [{'kind': 'macos'}, {'kind': 'swiftpm'}, {'kind': 'static-site'}]
        for platform, kinds in (('linux', {'static-site'}), ('darwin', {'macos', 'swiftpm', 'static-site'})):
            with patch('sys.platform', platform), patch('studio.config.load_config') as load, \
                 patch('studio.ci_setup.sign_in_to_packages') as sign_in, patch.object(toolchains, 'ensure') as ensure:
                load.return_value.components = components
                exec(compile(program, 'prepare', 'exec'), {})
            ensure.assert_called_once_with(kinds)
            sign_in.assert_called_once_with()

    def test_package_write_belongs_to_production_promotion_only(self):
        for name, job in self.jobs.items():
            permissions = job.get('permissions', {})
            if name == 'promote':
                self.assertEqual(permissions['packages'], 'write')
            else:
                self.assertNotEqual(permissions.get('packages'), 'write', name)

    def test_secrets_reach_only_release_jobs(self):
        for name in ('plan', 'emulator'):
            self.assertNotIn('secrets.', str(self.jobs[name]), name)
        # The lane's only secret is the Turbo cache signing key, and only a main push receives it.
        lane = dict(self.jobs['lane'])
        key = lane.pop('env')['TURBO_REMOTE_CACHE_SIGNATURE_KEY']
        self.assertNotIn('secrets.', str(lane))
        self.assertIn("github.ref == 'refs/heads/main'", key)
        self.assertIn("github.event_name == 'push'", key)
        self.assertTrue(key.strip().endswith("secrets.TURBO_REMOTE_CACHE_SIGNATURE_KEY || '' }}"), key)

    def test_main_web_lanes_and_candidates_share_the_studio_turbo_cache(self):
        for name in ('lane', 'candidate'):
            job = self.jobs[name]
            with self.subTest(job=name):
                self.assertEqual(job['permissions']['id-token'], 'write')
                self.assertIn('secrets.TURBO_REMOTE_CACHE_SIGNATURE_KEY', job['env']['TURBO_REMOTE_CACHE_SIGNATURE_KEY'])
                steps = job['steps']
                cache = next(i for i, step in enumerate(steps) if step.get('uses') == './engine/actions/turbo-cache')
                self.assertEqual(steps[cache]['with'], {
                    'workload-identity-provider': '${{ vars.GCP_TURBO_CACHE_WIF_PROVIDER }}',
                    'service-account': '${{ vars.GCP_TURBO_CACHE_SERVICE_ACCOUNT }}',
                    'api': '${{ vars.TURBO_API }}', 'team': '${{ vars.TURBO_TEAM }}'})
                check = next(i for i, step in enumerate(steps) if './run check' in step.get('run', '') or 'studio.ci create' in step.get('run', ''))
                self.assertLess(cache, check)

    def test_codeql_scans_public_products_on_every_change(self):
        codeql = self.jobs['codeql']
        self.assertIn('github.event.repository.private == false', codeql['if'])
        self.assertIn("needs.plan.outputs.codeql != '[]'", codeql['if'])
        self.assertEqual(codeql['runs-on'], 'ubuntu-latest')
        self.assertEqual(codeql['permissions']['security-events'], 'write')
        self.assertIn('fromJSON(needs.plan.outputs.codeql)', str(codeql['strategy']['matrix']))
        init = next(step for step in codeql['steps'] if 'codeql-action/init@' in step.get('uses', ''))
        self.assertEqual(init['with']['build-mode'], 'none')
        self.assertTrue(any('codeql-action/analyze@' in step.get('uses', '') for step in codeql['steps']))
        self.assertIn('codeql', needs(self.jobs['studio']))
        self.assertEqual(self.jobs['plan']['outputs']['codeql'], '${{ steps.plan.outputs.codeql }}')

    def test_public_candidates_carry_provenance_and_an_sbom(self):
        candidate = self.jobs['candidate']
        self.assertEqual(candidate['permissions']['attestations'], 'write')
        steps = candidate['steps']
        sbom = next(step for step in steps if 'anchore/sbom-action@' in step.get('uses', ''))
        self.assertEqual(sbom['with']['upload-artifact'], 'false')
        provenance = next(step for step in steps if 'attest-build-provenance@' in step.get('uses', ''))
        attest_sbom = next(step for step in steps if 'actions/attest-sbom@' in step.get('uses', ''))
        for step in (provenance, attest_sbom):
            self.assertIn('github.event.repository.private == false', step['if'])
        save = next(i for i, step in enumerate(steps) if step.get('name') == 'Save candidate and review artifacts')
        ready = next(i for i, step in enumerate(steps) if step.get('name') == 'Record readiness and notify the product owner')
        self.assertLess(steps.index(provenance), ready)
        self.assertLess(ready, save)
        self.assertEqual(steps[save]['if'],
                         "github.event.repository.private == false || needs.plan.outputs.direct == 'true'")

    def test_only_uploads_that_are_the_job_s_result_can_fail_it(self):
        # GitHub refuses every upload while the organization's artifact storage is full, and usage takes hours to
        # update after a cleanup. That skipped a Play release whose tests had passed.
        blocking = {(job_name, step.get('name')) for job_name, job in self.jobs.items() for step in job.get('steps', [])
                    if 'upload-artifact@' in step.get('uses', '') and step.get('continue-on-error') != 'true'}
        self.assertEqual(blocking, {('candidate', 'Save candidate and review artifacts'), ('diagnose', None),
                                    ('screenshots_record', 'Upload recorded screenshot references')})

    def test_every_artifact_upload_uses_one_day_retention_and_private_repos_prune(self):
        for job_name, job in self.jobs.items():
            for step in job.get('steps', []):
                if 'upload-artifact@' in step.get('uses', ''):
                    self.assertEqual(int(step['with']['retention-days']), 1, f"{job_name}: {step.get('name')}")
        prune = next(step for step in self.jobs['studio']['steps'] if step.get('name') == 'Prune superseded run artifacts on private repositories')
        self.assertIn('github.event.repository.private == true', prune['if'])

    def test_every_job_has_a_timeout(self):
        for name, job in self.jobs.items():
            self.assertIn('timeout-minutes', job, name)

    def test_candidate_receives_the_environment_firebase_config(self):
        prepare = next(step for step in self.jobs['candidate']['steps'] if 'studio.credentials --signing' in step.get('run', ''))
        self.assertEqual(prepare['env']['GOOGLE_SERVICES_JSON_BASE64'], '${{ secrets.GOOGLE_SERVICES_JSON_BASE64 }}')

    def test_deploying_jobs_stage_their_environments_worker_secrets(self):
        for job, environment in (('candidate', 'staging'), ('promote', 'production')):
            with self.subTest(job=job):
                self.assertEqual(self.jobs[job]['environment'], environment)
                steps = self.jobs[job]['steps']
                prepare = next(step for step in steps if 'studio.credentials' in step.get('run', '') and 'cleanup' not in step['run'])
                self.assertIn(f'--environment {environment}', prepare['run'])
                self.assertEqual(prepare['env']['STUDIO_ENVIRONMENT_SECRETS'], '${{ toJSON(secrets) }}')
                # No other step receives the whole secrets context.
                others = [step for step in steps if step is not prepare and 'toJSON(secrets)' in str(step)]
                self.assertEqual(others, [])
                cleanup = next(step for step in steps if 'studio.credentials cleanup' in step.get('run', ''))
                self.assertEqual(cleanup['if'], 'always()')

    def test_the_app_from_play_opens_after_a_candidate_or_when_the_tracks_are_inspected(self):
        job = self.jobs['play_app']
        self.assertIn("needs.candidate.result == 'success'", job['if'])
        self.assertIn("github.event.inputs.action == 'tracks'", job['if'])
        # Promotion accepts only a run where every job passed, so a crash has to fail this one.
        self.assertNotIn('continue-on-error', job)

    def test_google_cloud_sign_in_runs_only_for_products_that_use_it(self):
        for name, job in self.jobs.items():
            for step in job.get('steps', []):
                if 'google-github-actions/' in step.get('uses', ''):
                    with self.subTest(job=name, step=step.get('name')):
                        self.assertIn("needs.plan.outputs.google_cloud == 'true'", step.get('if', ''))

    def test_health_runs_on_schedule_and_may_file_issues(self):
        health = self.jobs['health']
        self.assertIn("github.event_name == 'schedule'", health['if'])
        self.assertEqual(health['permissions']['issues'], 'write')
        # Play vitals use the staging identity that already uploads to Play's internal track.
        self.assertTrue(health['environment']['name'].endswith("|| 'staging' }}"))
        self.assertEqual(health['permissions']['id-token'], 'write')
        self.assertIn('vars.STUDIO_STAGING_WIF_PROVIDER', str(health['steps']))
        self.assertIn('./run health', ' '.join(step.get('run', '') for step in health['steps']))

    def test_health_reads_the_access_token_from_production_without_a_deployment(self):
        health = self.jobs['health']
        # Only products whose probes sit behind Cloudflare Access enter the production environment.
        self.assertEqual(health['environment']['name'], "${{ needs.plan.outputs.health_access == 'true' && 'production' || 'staging' }}")
        self.assertEqual(health['environment']['deployment'], 'false')
        step = next(step for step in health['steps'] if './run health' in step.get('run', ''))
        self.assertEqual(step['env'], {'CLOUDFLARE_ACCESS_CLIENT_ID': '${{ secrets.CLOUDFLARE_ACCESS_CLIENT_ID }}',
                                       'CLOUDFLARE_ACCESS_CLIENT_SECRET': '${{ secrets.CLOUDFLARE_ACCESS_CLIENT_SECRET }}'})
        self.assertEqual(self.jobs['plan']['outputs']['health_access'], '${{ steps.plan.outputs.health_access }}')

    def test_only_a_product_with_daily_versions_runs_devices_on_a_schedule(self):
        def runs(job, event, *, private, emulators='[1]', daily=''):
            condition = self.jobs[job]['if'].removeprefix('${{').removesuffix('}}')
            for name, value in (('github.event_name', event), ('needs.plan.outputs.emulators', emulators),
                                ('needs.plan.outputs.daily_emulators', daily)):
                condition = condition.replace(name, repr(value))
            condition = condition.replace('github.event.repository.private == false', repr(not private))
            condition = condition.replace('!cancelled()', 'True').replace('&&', 'and').replace('||', 'or')
            return eval(condition.replace('\n', ' ').strip(), {'__builtins__': {}})

        for private in (False, True):
            # Without daily versions: every push, the dispatch that stands in for one, a public pull
            # request, and never a schedule.
            for event, expected in (('push', True), ('pull_request', not private), ('schedule', False),
                                    ('workflow_dispatch', False), ('repository_dispatch', True)):
                with self.subTest(event=event, private=private):
                    self.assertEqual(runs('emulator', event, private=private), expected)
                    self.assertFalse(runs('emulator', event, private=private, emulators='[]'))
                    self.assertFalse(runs('daily', event, private=private))
            for job in ('emulator', 'daily'):
                self.assertTrue(runs(job, 'schedule', private=private, daily='[2]'))

    def test_a_fix_is_proven_without_credentials_and_merged_without_its_code(self):
        prove, merge = self.jobs['fix_proof'], self.jobs['land_fix']
        self.assertIn('github.event.pull_request.head.repo.full_name == github.repository', prove['if'])
        self.assertEqual(prove['permissions'], {'contents': 'read', 'packages': 'read'})
        self.assertNotIn('environment', prove)
        self.assertNotIn('secrets.', str(prove))
        self.assertEqual(set(needs(merge)), {'plan', 'fix_proof', 'studio'})
        self.assertEqual(merge['permissions'], {'contents': 'write', 'id-token': 'write'})
        checkouts = [step['with'] for step in merge['steps'] if step.get('uses', '').startswith('actions/checkout')]
        self.assertEqual([item['repository'] for item in checkouts], ['TheHypertextStudio/release-engineering'])
        self.assertEqual(merge['steps'][-1]['env']['STUDIO_CHECKS'], '${{ needs.studio.result }}')
        # Shell text never holds what the pull request's code printed.
        self.assertNotIn('${{', merge['steps'][-1]['run'])

    def test_store_crashes_are_sent_even_when_a_probe_fails(self):
        step = next(step for step in self.jobs['health']['steps'] if 'studio.crashes' in step.get('run', ''))
        self.assertIn('!cancelled()', step['if'])
        self.assertEqual(set(step['env']), {'APPLE_API_PRIVATE_KEY', 'APPLE_API_KEY_ID', 'APPLE_API_ISSUER'})

    def test_the_daily_tests_report_to_an_issue(self):
        report = self.jobs['daily']
        self.assertEqual(set(needs(report)), {'plan', 'emulator'})
        self.assertEqual(report['permissions'], {'contents': 'read', 'issues': 'write'})
        step = report['steps'][-1]
        self.assertIn('studio.daily', step['run'])
        self.assertEqual(step['env']['STUDIO_RESULT'], '${{ needs.emulator.result }}')
        self.assertEqual(self.jobs['plan']['permissions'], {'contents': 'read', 'actions': 'read'})
        self.assertIn('daily', needs(self.jobs['studio']))

    def test_jobs_github_drops_are_rerun(self):
        dropped = self.jobs['dropped']
        self.assertIn("github.event_name == 'schedule'", dropped['if'])
        self.assertIn("github.event.inputs.action == 'health'", dropped['if'])
        self.assertEqual(dropped['permissions'], {'contents': 'read', 'actions': 'write'})
        self.assertIn('studio.dropped', dropped['steps'][-1]['run'])
        ask = self.jobs['studio']['steps'][0]
        self.assertIn('!cancelled() && (', ask['if'])
        for result in ('cancelled', 'abandoned'):
            self.assertIn(f"contains(needs.*.result, '{result}')", ask['if'])
        self.assertIn('studio.yml/dispatches', ask['run'])
        # A lost request must not replace the verdict of the check itself.
        self.assertEqual(ask['continue-on-error'], 'true')

    def test_aggregate_check_fails_when_any_job_failed(self):
        studio = self.jobs['studio']
        self.assertIn('always()', studio['if'])
        self.assertTrue({'plan', 'lane', 'emulator', 'candidate'} <= set(needs(studio)))


class RepositoryWorkflowTests(unittest.TestCase):
    def test_pin_and_per_product_lifecycle_workflows_are_gone(self):
        for name in ('update-pins.yml', 'candidate.yml', 'promote.yml', 'validate.yml'):
            self.assertFalse((WORKFLOWS / name).exists(), name)
        self.assertFalse((ROOT / 'studio/pins.py').exists())

    def test_release_moves_v1_only_after_ci_passes_on_main(self):
        release = load(WORKFLOWS / 'release.yml')
        trigger = release['on']['workflow_run']
        self.assertEqual(trigger['branches'], ['main'])
        job = next(iter(release['jobs'].values()))
        self.assertIn("github.event.workflow_run.conclusion == 'success'", job['if'])
        text = (WORKFLOWS / 'release.yml').read_text()
        self.assertIn('refs/tags/v1', text)
        self.assertIn('github.event.workflow_run.head_sha', text)


class AcceptanceLaneTests(unittest.TestCase):
    def setUp(self):
        self.jobs = load(WORKFLOWS / 'product.yml')['jobs']

    def test_every_lane_runs_acceptance_and_keeps_screenshots_briefly(self):
        steps = self.jobs['lane']['steps']
        runs = [step.get('run', '') for step in steps]
        self.assertTrue(any(command.startswith('./run acceptance') for command in runs))
        upload = next(step for step in steps if step.get('name') == 'Keep UI test screenshots and flow videos')
        self.assertLessEqual(int(upload['with']['retention-days']), 3)

    def test_signed_installer_acceptance_runs_on_a_fresh_hosted_mac_after_the_candidate(self):
        job = self.jobs['installer']
        self.assertEqual(job['runs-on'], '${{ fromJSON(needs.plan.outputs.installer_runner) }}')
        self.assertIn('candidate', needs(job))
        self.assertIn('timeout-minutes', job)
        self.assertIn("needs.plan.outputs.direct == 'true'", job['if'])
        self.assertIn('installer', needs(self.jobs['studio']))

    def test_an_installer_rerun_fetches_the_candidate_of_the_attempt_that_built_it(self):
        candidate = self.jobs['candidate']
        saved = [step['with']['name'] for step in candidate['steps'] if 'upload-artifact' in step.get('uses', '')]
        self.assertIn('candidate-' + candidate['outputs']['id'], saved)
        fetch = next(s for s in self.jobs['installer']['steps'] if s.get('name') == 'Fetch the candidate this run built')
        self.assertEqual(fetch['env']['CANDIDATE_ID'], '${{ needs.candidate.outputs.id }}')
        self.assertNotIn('run_attempt', json.dumps(self.jobs['installer']))

    def test_the_installer_reads_its_candidate_without_write_access(self):
        # GitHub answers "release not found" for a draft when the job's token is read-only.
        installer = self.jobs['installer']
        self.assertEqual(installer['permissions'], {'contents': 'read', 'actions': 'read'})
        fetch = next(s for s in installer['steps'] if s.get('name') == 'Fetch the candidate this run built')
        self.assertIn('gh run download "$GITHUB_RUN_ID"', fetch['run'])
        self.assertNotIn('gh release download', fetch['run'])
        # Whenever the installer runs, the candidate job must have kept the artifact it reads.
        save = next(s for s in self.jobs['candidate']['steps'] if s.get('name') == 'Save candidate and review artifacts')
        self.assertIn("needs.plan.outputs.direct == 'true'", save['if'])
        self.assertIn("needs.plan.outputs.direct == 'true'", installer['if'])

if __name__ == '__main__':
    unittest.main()


class WorkloadIdentityTests(unittest.TestCase):
    def test_product_identities_bind_the_shared_pipeline_and_its_environment(self):
        module = (ROOT / 'infra/modules/product').glob('*.tf')
        text = '\n'.join(path.read_text() for path in module)
        self.assertIn(".github/workflows/product.yml@refs/tags/${var.tooling_channel}", text)
        self.assertIn("assertion.environment == 'staging'", text)
        self.assertIn("assertion.environment == 'production'", text)
        for retired in ('candidate.yml', 'promote.yml', 'reconcile-store.yml', 'diagnose.yml', 'update-pins.yml',
                        'tooling_revision', 'pin_update_credential_names'):
            self.assertNotIn(retired, text)
