"""写入保护回归；仅模拟远端边界，不访问飞书。"""
import contextlib
import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wiki
import md_compat as mc

class WriteSafetyTests(unittest.TestCase):
    def setUp(self):
        network = patch.object(wiki, "http", side_effect=AssertionError("测试禁止网络请求"))
        network.start()
        self.addCleanup(network.stop)

    def test_overwrite_rejects_changed_or_unknown_revision(self):
        for revision in (8, None):
            with self.subTest(revision=revision), patch.object(wiki, '_lc_fetch', side_effect=[{'revision_id': 7, 'content': '<unknown/>'}, {'content': 'old'}]), patch.object(mc, 'plan_block_ops', return_value=None), patch.object(mc, 'plan_section_ops', return_value=None), patch.object(wiki, '_docx_revision', return_value=revision), patch.object(wiki, '_lc_update') as write:
                with self.assertRaises(SystemExit):
                    wiki._lc_write_doc('fake', 'doc', 'title', 'new', True)
                write.assert_not_called()

    def test_patch_rejects_unknown_revision(self):
        with patch.object(wiki, '_lc_fetch', side_effect=[{'revision_id': 7, 'content': '<p id="p">old</p>'}, {'content': 'old'}]), patch.object(wiki, '_docx_revision', return_value=None), patch.object(wiki, '_apply_op') as write:
            with self.assertRaises(SystemExit):
                wiki._lc_write_doc('fake', 'doc', 'title', 'new')
            write.assert_not_called()

    def test_title_append_uses_append_not_patch(self):
        args = SimpleNamespace(node_token=None, title='标题', parent='parent', doc_class=None, mode='append', content='新增', content_file=None, allow_overwrite=False)
        with patch.object(wiki, 'tenant_access_token', return_value='fake'), patch.object(wiki, 'resolve_node', return_value={'space_id': 'space'}), patch.object(wiki, 'find_sibling_by_title', return_value={'obj_type': 'docx', 'obj_token': 'doc', 'node_token': 'node'}), patch.object(wiki.larkcli, 'available', return_value=True), patch.object(wiki, '_lc_update') as append, patch.object(wiki, '_lc_write_doc') as rewrite, contextlib.redirect_stdout(io.StringIO()):
            wiki.cmd_create_or_update_doc(args)
            append.assert_called_once_with('fake', 'doc', ['--command', 'append'], '新增')
            rewrite.assert_not_called()

    def test_parent_works_before_or_after_every_subcommand(self):
        cases = [('get-doc', ['--title', 'x']), ('create-or-update-doc', ['--title', 'x', '--content', 'x']), ('list-bitable-rows', ['--title', 'x']), ('delete-doc', ['--title', 'x']), ('move-doc', ['--title', 'x', '--target-parent', 'target']), ('create-or-update-bitable', ['--title', 'x', '--schema', '[]']), ('delete-bitable-rows', ['--title', 'x', '--record-ids', 'r']), ('upsert-bitable-row', ['--title', 'x', '--match-field', 'id', '--fields', '{}'])]
        for cmd, flags in cases:
            for argv in (['wiki.py', '--parent', 'parent', cmd, *flags], ['wiki.py', cmd, *flags, '--parent', 'parent']):
                with self.subTest(argv=argv), patch.object(sys, 'argv', argv), patch.object(wiki, 'cmd_' + cmd.replace('-', '_')) as run:
                    wiki.main()
                    self.assertEqual(run.call_args.args[0].parent, 'parent')

    def test_list_depth_and_color_changes_are_detected(self):
        self.assertNotEqual(mc.comparable('- a\n  - b'), mc.comparable('- a\n- b'))
        self.assertNotEqual(mc.comparable(mc.to_lark_markdown('==红==')), mc.comparable('红'))
        self.assertEqual(mc.comparable('- a\n    - b'), mc.comparable('- a\n  - b'))

    def test_red_style_xml_roundtrip_is_idempotent(self):
        xml = '<p id="p"><span text-color="red">红</span></p>'
        self.assertEqual(mc.plan_block_ops(mc.to_lark_markdown('==红=='), '红', xml), [])
        ops = mc.plan_block_ops('红', '红', xml)
        self.assertEqual(ops[0]['content'], '红')

    def test_ambiguous_red_export_refuses_patch(self):
        xml = '<p id="p"><span text-color="red">红</span>和红</p>'
        self.assertIsNone(mc.plan_block_ops('红和红', '红和红', xml))

    def test_append_without_cli_stops_before_remote_mutation(self):
        args = SimpleNamespace(node_token=None, title='标题', mode='append')
        with patch.object(wiki.larkcli, 'available', return_value=False), patch.object(wiki, 'tenant_access_token') as auth:
            with self.assertRaises(SystemExit):
                wiki.cmd_create_or_update_doc(args)
            auth.assert_not_called()

    def test_styled_markdown_roundtrip_preserves_red(self):
        markdown = mc.from_lark_markdown('<span text-color="red">红</span>')
        self.assertEqual(markdown.strip(), '==红==')
        self.assertEqual(mc.to_lark_markdown(markdown).strip(), '<span text-color="red">红</span>')

    def test_get_doc_restores_red_from_same_revision_xml(self):
        args = SimpleNamespace(node_token='node', with_meta=True, out_file=None)
        output = io.StringIO()
        with patch.object(wiki, 'tenant_access_token', return_value='fake'), patch.object(wiki, 'resolve_node', return_value={'obj_type':'docx', 'obj_token':'doc', 'title':'标题'}), patch.object(wiki.larkcli, 'available', return_value=True), patch.object(wiki, '_lc_fetch', side_effect=[{'content':'<title>标题</title><p id="p"><span text-color="red">红</span></p>', 'revision_id':7}, {'content':'红', 'revision_id':7}]), contextlib.redirect_stdout(output):
            wiki.cmd_get_doc(args)
        import json
        self.assertEqual(json.loads(output.getvalue())['content'].strip(), '==红==')

    def test_delete_requires_explicit_confirmation_before_any_remote_call(self):
        with patch.object(wiki, 'tenant_access_token') as auth:
            with self.assertRaises(SystemExit):
                wiki.cmd_delete_doc(SimpleNamespace(yes=False))
            auth.assert_not_called()

    def test_delete_uses_cli_and_preserves_children(self):
        args = SimpleNamespace(yes=True, title='标题')
        node = {'obj_type':'docx', 'space_id':'space', 'node_token':'node', 'obj_token':'doc'}
        with patch.object(wiki, 'tenant_access_token', return_value='fake'), patch.object(wiki, 'resolve_target', return_value=node), patch.object(wiki.larkcli, 'available', return_value=True), patch.object(wiki, '_lc', return_value={}) as call, contextlib.redirect_stdout(io.StringIO()):
            wiki.cmd_delete_doc(args)
            call.assert_called_once_with('fake', ['wiki', '+node-delete', '--node-token', 'node', '--obj-type', 'wiki', '--space-id', 'space', '--include-children=false', '--yes'])

    def test_matching_revision_allows_patch_and_overwrite(self):
        for overwrite in (False, True):
            xml = '<unknown/>' if overwrite else '<p id="p">old</p>'
            with self.subTest(overwrite=overwrite), patch.object(wiki, '_lc_fetch', side_effect=[{'revision_id':7, 'content':xml}, {'content':'old'}]), patch.object(wiki, '_docx_revision', return_value=7), patch.object(wiki, '_apply_op') as block_write, patch.object(wiki, '_lc_update') as full_write, contextlib.redirect_stderr(io.StringIO()):
                wiki._lc_write_doc('fake', 'doc', 'title', 'new', overwrite)
                self.assertEqual(full_write.call_count, int(overwrite))
                self.assertEqual(block_write.call_count, int(not overwrite))

    def test_wrong_node_type_stops_before_document_operation(self):
        args = SimpleNamespace(node_token='node', parent=None)
        with patch.object(wiki, 'resolve_node', return_value={'obj_type':'bitable'}):
            with self.assertRaises(SystemExit):
                wiki.resolve_target('fake', args, want_obj_type='docx')
