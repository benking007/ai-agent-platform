"""Offline runtime shutdown: pre-drain admission and bounded independent cleanup."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack, asynccontextmanager, contextmanager
from pathlib import Path
import tempfile
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

from app import config, main, runtime_shutdown, service_role
from app.background_tasks import set_background_tasks_accepting
from app.jobs import chat_jobs_accepting, set_chat_jobs_accepting


@contextmanager
def isolated_startup(*, scheduler, recover):
    """Keep the real service lifespan while replacing its external I/O."""
    with ExitStack() as stack:
        for target in (
            'app.main.init_db', 'app.skill_service.bootstrap_creator',
            'app.notify.settle_interrupted_deliveries',
            'app.main.cleanup_orphaned_automation_runs',
            'app.main.cleanup_orphaned_chat_jobs',
            'app.main.cleanup_orphaned_mybot_runs',
            'app.points.reconcile_point_reservations',
            'app.automation_runner.validate_automation_agent_config',
            'app.config.validate_runtime_config',
        ):
            stack.enter_context(patch(target))
        stack.enter_context(patch.object(main, 'scheduler_loop', side_effect=scheduler))
        stack.enter_context(patch('app.mybot_turn_worker.recover_and_drain', side_effect=recover))
        for target in ('app.agent_tools.register_ifund_mcp', 'app.agent_tools.register_user_data_mcp'):
            stack.enter_context(patch(target, new_callable=AsyncMock, return_value=True))
        for target in ('app.jobs.drain_chat_jobs', 'app.main.drain_background_tasks',
                       'app.agent_tools.shutdown_ifund_mcp', 'app.agent_tools.shutdown_user_data_mcp',
                       'app.main.close_http_client', 'app.llm.close_http_client'):
            stack.enter_context(patch(target, new_callable=AsyncMock))
        engine = Mock()
        stack.enter_context(patch.dict(service_role._CONTROL_COMPONENTS, {'engine': engine}, clear=True))
        yield engine


class RuntimeShutdownLifespanTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='myfund-shutdown-')
        self.addCleanup(self.temp.cleanup)
        settings = patch.multiple(config, DB_ENGINE='sqlite',
            DB_PATH=str(Path(self.temp.name) / 'unused-test.db'), SCHEDULER_ENABLED=True)
        settings.start(); self.addCleanup(settings.stop)
        runtime_shutdown.reset_shutdown_state()
        self.addCleanup(runtime_shutdown.reset_shutdown_state)
        self.addCleanup(set_background_tasks_accepting, True)
        self.addCleanup(set_chat_jobs_accepting, True)

    async def _finish_released_cleanup(self):
        pending = [task for task in main._SHUTDOWN_CLEANUP_TASKS
                   if task.get_loop() is asyncio.get_running_loop() and not task.done()]
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=1.0)

    async def test_cancellation_resistant_stop_does_not_block_later_cleanup(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def stubborn():
            entered.set()
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue
        later = AsyncMock()
        deadline = asyncio.get_running_loop().time() + .5
        try:
            with self.assertLogs('app.main', level='INFO') as logs:
                result = await asyncio.wait_for(main._run_shutdown_step(
                    'stubborn', stubborn, deadline=deadline, timeout=.02), timeout=.3)
                self.assertFalse(result)
                self.assertTrue(entered.is_set())
                self.assertTrue(await main._run_shutdown_step(
                    'later_http', later, deadline=deadline, timeout=.1))
            later.assert_awaited_once()
            self.assertTrue(any('timed out name=stubborn' in line and 'duration=' in line for line in logs.output))
            self.assertTrue(any('completed name=later_http' in line for line in logs.output))
        finally:
            release.set()
            await self._finish_released_cleanup()

    async def test_stopper_error_does_not_skip_other_components(self):
        async def failed():
            raise RuntimeError('synthetic stop failure')
        later = AsyncMock()
        deadline = asyncio.get_running_loop().time() + .5
        with self.assertLogs('app.main', level='WARNING'):
            self.assertFalse(await main._run_shutdown_step('failed', failed, deadline=deadline))
        self.assertTrue(await main._run_shutdown_step('later', later, deadline=deadline))
        later.assert_awaited_once()

    async def test_producers_cancel_first_and_one_stuck_stopper_does_not_skip_http_mcp(self):
        stopped, release = asyncio.Event(), asyncio.Event()
        async def producer():
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        task = asyncio.create_task(producer(), name='synthetic-producer')
        await asyncio.sleep(0)
        class Wechat:
            async def stop(self):
                while not release.is_set():
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        continue
        async def drain(**_kwargs):
            self.assertTrue(stopped.is_set())
        chat, background = AsyncMock(side_effect=drain), AsyncMock(side_effect=drain)
        fin_http, llm_http, ifund = AsyncMock(), AsyncMock(), AsyncMock()
        real_step = main._run_shutdown_step
        async def quick_step(name, action, **kwargs):
            return await real_step(name, action, **{**kwargs, 'timeout': min(kwargs.get('timeout', 5), .03)})
        try:
            with patch('app.jobs.drain_chat_jobs', new=chat), \
                 patch.object(main, 'drain_background_tasks', new=background), \
                 patch.object(main, 'close_http_client', new=fin_http), \
                 patch('app.llm.close_http_client', new=llm_http), \
                 patch('app.agent_tools.shutdown_user_data_mcp', new=AsyncMock(side_effect=RuntimeError('synthetic MCP stop error'))), \
                 patch('app.agent_tools.shutdown_ifund_mcp', new=ifund), \
                 patch.object(main, '_run_shutdown_step', side_effect=quick_step), \
                 self.assertLogs('app.main', level='WARNING'):
                await asyncio.wait_for(main._shutdown_runtime_components(
                    producers=[None, task], wechat=Wechat()), timeout=.5)
            self.assertTrue(task.done())
            chat.assert_awaited_once_with(timeout=5.0)
            background.assert_awaited_once_with(timeout=5.0)
            fin_http.assert_awaited_once()
            llm_http.assert_awaited_once()
            ifund.assert_awaited_once()
        finally:
            release.set()
            await self._finish_released_cleanup()

    async def test_signal_callback_closes_admission_without_database_io(self):
        installed = []
        restore = Mock()
        def install(callback):
            installed.append(callback)
            return restore
        @asynccontextmanager
        async def service(_app, *, on_shutdown):
            set_background_tasks_accepting(True)
            set_chat_jobs_accepting(True)
            yield
            on_shutdown()
        with patch('app.runtime_shutdown.install_shutdown_signal_handlers', side_effect=install), \
             patch.object(main, '_service_lifespan', new=service), \
             patch('app.db.get_conn', side_effect=AssertionError('signal callback must not access DB')) as database:
            async with main.lifespan(main.app):
                self.assertTrue(chat_jobs_accepting())
                installed[0]()
                self.assertFalse(chat_jobs_accepting())
                from app import background_tasks
                self.assertFalse(background_tasks._ACCEPTING)
        database.assert_not_called()
        restore.assert_called_once()
        self.assertTrue(runtime_shutdown.is_shutting_down())

    async def test_startup_exception_always_restores_signal_handlers_and_closes_admission(self):
        restore = Mock()
        @asynccontextmanager
        async def service(_app, **_kwargs):
            raise RuntimeError('synthetic startup failure')
            yield
        with patch('app.runtime_shutdown.install_shutdown_signal_handlers', return_value=restore), \
             patch.object(main, '_service_lifespan', new=service):
            with self.assertRaisesRegex(RuntimeError, 'synthetic startup failure'):
                async with main.lifespan(main.app):
                    self.fail('startup must not yield')
        restore.assert_called_once()
        self.assertFalse(chat_jobs_accepting())
        self.assertTrue(runtime_shutdown.is_shutting_down())

    async def test_partial_real_startup_cancels_already_started_scheduler(self):
        cancelled = asyncio.Event()
        async def scheduler():
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        async def fail_recovery():
            await asyncio.sleep(0)
            raise RuntimeError('synthetic recovery failure')
        restore = Mock()
        with isolated_startup(scheduler=scheduler, recover=fail_recovery) as engine, \
             patch('app.runtime_shutdown.install_shutdown_signal_handlers', return_value=restore):
            with self.assertRaisesRegex(RuntimeError, 'synthetic recovery failure'):
                async with main.lifespan(main.app):
                    self.fail('partial startup must not yield')
        self.assertTrue(cancelled.is_set())
        self.assertFalse(chat_jobs_accepting())
        engine.assert_not_called()
        restore.assert_called_once()

    async def test_shutdown_arriving_during_startup_cannot_reopen_admission(self):
        callback = []
        restore = Mock()
        def install(on_shutdown):
            callback.append(on_shutdown)
            return restore
        async def scheduler():
            await asyncio.Event().wait()
        async def interrupted_recovery():
            runtime_shutdown.begin_shutdown('synthetic-startup-signal')
            callback[0]()
        with isolated_startup(scheduler=scheduler, recover=interrupted_recovery) as engine, \
             patch('app.runtime_shutdown.install_shutdown_signal_handlers', side_effect=install):
            with self.assertRaisesRegex(RuntimeError, 'shutdown requested during startup'):
                async with main.lifespan(main.app):
                    self.fail('stopping process must not become ready')
        self.assertFalse(chat_jobs_accepting())
        engine.assert_not_called()
        restore.assert_called_once()


class RuntimeShutdownDeployTests(TestCase):
    def test_both_uvicorn_launch_paths_have_application_drain_timeout(self):
        script = (Path(__file__).resolve().parents[1] / 'deploy.sh').read_text()
        self.assertEqual(script.count('--timeout-graceful-shutdown 15'), 1)
        self.assertEqual(script.count('$(_uvicorn_args)'), 2)
        self.assertNotIn('TimeoutStopSec=', script)
        self.assertNotIn('KillMode=', script)
