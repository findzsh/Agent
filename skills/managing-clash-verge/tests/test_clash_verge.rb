require "minitest/autorun"
require "tmpdir"
require "yaml"

require_relative "../scripts/clash_verge"

class ClashVergeTest < Minitest::Test
  def test_normalize_domain_accepts_host_and_url
    assert_equal "example.com", ClashVerge.normalize_domain("EXAMPLE.com")
    assert_equal "api.example.com", ClashVerge.normalize_domain("https://api.example.com/path")
  end

  def test_normalize_domain_rejects_injection_and_ip
    assert_raises(ArgumentError) { ClashVerge.normalize_domain("example.com,DIRECT") }
    assert_raises(ArgumentError) { ClashVerge.normalize_domain("10.0.0.1") }
  end

  def test_find_profile_uses_exact_remote_profile_name
    data = {
      "current" => "dog",
      "items" => [
        { "uid" => "cro", "name" => "CroLAX", "type" => "remote" },
        { "uid" => "dog", "name" => "狗狗加速.com", "type" => "remote" }
      ]
    }

    assert_equal "cro", ClashVerge.find_profile(data, "CroLAX").fetch("uid")
    assert_raises(ArgumentError) { ClashVerge.find_profile(data, "crolax") }
  end

  def test_managed_rule_block_is_inserted_and_replaced_without_touching_other_rules
    source = <<~JS
      function main(config) {
        const domains = [
          "DOMAIN-SUFFIX,existing.example,DIRECT",
        ]
        return config;
      }
    JS

    inserted = ClashVerge.replace_managed_rules(source, ["DOMAIN-SUFFIX,new.example,DIRECT"])
    assert_includes inserted, ClashVerge::RULES_BEGIN
    assert_includes inserted, '"DOMAIN-SUFFIX,new.example,DIRECT",'
    assert_includes inserted, '"DOMAIN-SUFFIX,existing.example,DIRECT",'

    replaced = ClashVerge.replace_managed_rules(inserted, ["DOMAIN-SUFFIX,new.example,${aiProxy}"])
    assert_equal 1, replaced.scan(ClashVerge::RULES_BEGIN).length
    assert_includes replaced, '`DOMAIN-SUFFIX,new.example,${aiProxy}`,'
    refute_includes replaced, '"DOMAIN-SUFFIX,new.example,DIRECT",'
  end

  def test_build_rule_supports_direct_proxy_and_reject
    assert_equal "DOMAIN-SUFFIX,example.com,DIRECT", ClashVerge.build_rule("example.com", "direct")
    assert_equal "DOMAIN-SUFFIX,example.com,${aiProxy}", ClashVerge.build_rule("example.com", "proxy")
    assert_equal "DOMAIN-SUFFIX,example.com,REJECT", ClashVerge.build_rule("example.com", "reject")
  end

  def test_atomic_yaml_update_preserves_other_profile_fields
    Dir.mktmpdir do |dir|
      path = File.join(dir, "profiles.yaml")
      File.write(path, YAML.dump({ "current" => "old", "items" => [{ "uid" => "new", "name" => "CroLAX", "type" => "remote", "url" => "secret" }] }))

      ClashVerge.write_current_profile(path, "new")
      result = YAML.safe_load(File.binread(path), permitted_classes: [], aliases: true)
      assert_equal "new", result.fetch("current")
      assert_equal "secret", result.fetch("items").first.fetch("url")
    end
  end

  def test_update_runtime_rules_only_replaces_the_managed_precedence_slot
    rules = [
      "DOMAIN-SUFFIX,example.com,DIRECT",
      "DOMAIN-SUFFIX,manual.example,DIRECT",
      "DOMAIN-SUFFIX,example.com,DIRECT"
    ]

    added = ClashVerge.update_runtime_rules(rules, "example.com", "DOMAIN-SUFFIX,example.com,Proxy", remove: false)
    assert_equal "DOMAIN-SUFFIX,example.com,Proxy", added.first
    assert_equal 2, added.count { |item| item.include?("example.com") }

    removed = ClashVerge.update_runtime_rules(added, "example.com", nil, remove: true)
    assert_equal rules.drop(1), removed
  end
end
