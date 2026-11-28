#!/usr/bin/env ruby

require "cgi"
require "digest"
require "fileutils"
require "ipaddr"
require "json"
require "open3"
require "optparse"
require "tempfile"
require "time"
require "uri"
require "yaml"

module ClashVerge
  APP_NAME = "Clash Verge"
  DEFAULT_HOME = File.expand_path("~/Library/Application Support/io.github.clash-verge-rev.clash-verge-rev")
  DEFAULT_SOCKET = "/tmp/verge/verge-mihomo.sock"
  RULES_BEGIN = "// CODEX-MANAGED-RULES-BEGIN"
  RULES_END = "// CODEX-MANAGED-RULES-END"
  RULE_PATTERN = /\A(?:DOMAIN|DOMAIN-SUFFIX),([^,]+),(DIRECT|REJECT|\$\{aiProxy\})\z/

  module_function

  def url_encode(value)
    CGI.escape(value.to_s).gsub("+", "%20")
  end

  def load_yaml(path)
    YAML.safe_load(File.binread(path), permitted_classes: [Time], aliases: true) || {}
  rescue Psych::Exception => e
    raise ArgumentError, "YAML 解析失败 #{path}: #{e.message}"
  end

  def normalize_domain(value)
    raw = value.to_s.strip
    raise ArgumentError, "域名不能为空" if raw.empty?
    raise ArgumentError, "域名包含非法分隔符" if raw.match?(/[\s,\r\n]/)

    host = if raw.include?("://")
      uri = URI.parse(raw)
      raise ArgumentError, "只接受 http/https URL" unless %w[http https].include?(uri.scheme)
      uri.host
    else
      raw
    end
    host = host.to_s.downcase.sub(/\A\.+/, "").sub(/\.+\z/, "")
    raise ArgumentError, "无效域名" unless host.match?(/\A(?=.{1,253}\z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\z/)
    begin
      IPAddr.new(host)
      raise ArgumentError, "IP 地址请使用 IP-CIDR 规则，本命令只接受域名"
    rescue IPAddr::InvalidAddressError
      host
    end
  rescue URI::InvalidURIError
    raise ArgumentError, "无效 URL 或域名"
  end

  def find_profile(data, name)
    matches = Array(data["items"]).select { |item| item["type"] == "remote" && item["name"] == name }
    raise ArgumentError, "未找到远程订阅：#{name}" if matches.empty?
    raise ArgumentError, "存在多个同名远程订阅：#{name}" if matches.length > 1
    matches.first
  end

  def profile_name(data, uid)
    Array(data["items"]).find { |item| item["uid"] == uid }&.fetch("name", nil)
  end

  def build_rule(domain, policy, exact: false)
    normalized = normalize_domain(domain)
    target = case policy.downcase
             when "direct" then "DIRECT"
             when "proxy" then "${aiProxy}"
             when "reject" then "REJECT"
             else raise ArgumentError, "策略只能是 direct、proxy 或 reject"
             end
    "#{exact ? 'DOMAIN' : 'DOMAIN-SUFFIX'},#{normalized},#{target}"
  end

  def managed_rules(source)
    block = source[/#{Regexp.escape(RULES_BEGIN)}\n(.*?)\n\s*#{Regexp.escape(RULES_END)}/m, 1]
    return [] unless block
    block.lines.map do |line|
      value = line.strip.sub(/,\z/, "")
      next if value.empty?
      if value.start_with?("`") && value.end_with?("`")
        value[1..-2]
      elsif value.start_with?('"') && value.end_with?('"')
        value[1..-2]
      else
        JSON.parse(value)
      end
    rescue JSON::ParserError
      raise ArgumentError, "托管规则块包含无法解析的内容：#{line.strip}"
    end.compact
  end

  def replace_managed_rules(source, rules)
    clean = rules.uniq.sort
    rendered = clean.map do |rule|
      raise ArgumentError, "非法托管规则：#{rule}" unless rule.match?(RULE_PATTERN)
      literal = rule.include?("${aiProxy}") ? "`#{rule}`" : JSON.generate(rule)
      "    #{literal},"
    end.join("\n")
    block = "  #{RULES_BEGIN}\n#{rendered}\n  #{RULES_END}"

    if source.include?(RULES_BEGIN) || source.include?(RULES_END)
      pattern = /\s*#{Regexp.escape(RULES_BEGIN)}.*?#{Regexp.escape(RULES_END)}/m
      raise ArgumentError, "托管规则标记不完整" unless source.match?(pattern)
      source.sub(pattern, "\n#{block}")
    else
      anchor = /(const\s+domains\s*=\s*\[\s*\n)/
      raise ArgumentError, "脚本中未找到 const domains = [，无法安全插入规则" unless source.match?(anchor)
      source.sub(anchor, "\\1#{block}\n")
    end
  end

  def atomic_write(path, content, mode: nil)
    dir = File.dirname(path)
    Tempfile.create([".codex-clash-", ".tmp"], dir) do |tmp|
      tmp.binmode
      tmp.write(content)
      tmp.flush
      tmp.fsync
      File.chmod(mode || (File.stat(path).mode & 0o777), tmp.path) if File.exist?(path)
      File.rename(tmp.path, path)
    end
  end

  def backup(path)
    stamp = Time.now.strftime("%Y%m%d-%H%M%S")
    destination = "#{path}.bak-codex-#{stamp}"
    FileUtils.cp(path, destination, preserve: true)
    File.chmod(0o600, destination)
    destination
  end

  def write_current_profile(path, uid)
    data = load_yaml(path)
    data["current"] = uid
    atomic_write(path, YAML.dump(data))
  end

  def update_runtime_rules(rules, domain, rule, remove:)
    result = Array(rules).dup
    index = result.index do |item|
      parts = item.to_s.split(",")
      %w[DOMAIN DOMAIN-SUFFIX].include?(parts[0]) && parts[1] == domain
    end
    result.delete_at(index) if index
    result.unshift(rule) unless remove
    result
  end

  class Client
    def initialize(socket: DEFAULT_SOCKET)
      @socket = socket
    end

    def request(method, path, body: nil, timeout: 15)
      raise "mihomo socket 不存在：#{@socket}" unless File.socket?(@socket)
      command = ["curl", "--fail-with-body", "--silent", "--show-error", "--max-time", timeout.to_s,
                 "--unix-socket", @socket, "-X", method, "http://localhost#{path}"]
      if body
        command += ["-H", "Content-Type: application/json", "--data", JSON.generate(body)]
      end
      stdout, stderr, status = Open3.capture3(*command)
      raise "mihomo API 失败：#{stderr.strip.empty? ? stdout.strip : stderr.strip}" unless status.success?
      stdout.strip.empty? ? nil : JSON.parse(stdout)
    rescue JSON::ParserError => e
      raise "mihomo API 返回无效 JSON：#{e.message}"
    end

    def proxies
      request("GET", "/proxies").fetch("proxies")
    end

    def select(group, node)
      encoded = ClashVerge.url_encode(group)
      request("PUT", "/proxies/#{encoded}", body: { "name" => node })
      current = proxies.fetch(group).fetch("now")
      raise "节点切换验证失败：当前为 #{current}" unless current == node
      current
    end

    def delay(name, url:, timeout:)
      encoded_name = ClashVerge.url_encode(name)
      encoded_url = ClashVerge.url_encode(url)
      request("GET", "/proxies/#{encoded_name}/delay?url=#{encoded_url}&timeout=#{Integer(timeout)}", timeout: Integer(timeout) / 1000 + 5)
    end

    def reload(path)
      request("PUT", "/configs?force=true", body: { "path" => path }, timeout: 30)
    end
  end

  class App
    attr_reader :home, :profiles_path, :runtime_path

    def initialize(home: ENV.fetch("CLASH_VERGE_HOME", DEFAULT_HOME), socket: ENV.fetch("CLASH_VERGE_SOCKET", DEFAULT_SOCKET))
      @home = home
      @profiles_path = File.join(home, "profiles.yaml")
      @runtime_path = File.join(home, "clash-verge.yaml")
      @check_path = File.join(home, "clash-verge-check.yaml")
      @client = Client.new(socket: socket)
    end

    def profiles
      ClashVerge.load_yaml(profiles_path)
    end

    def list_profiles
      current = profiles["current"]
      Array(profiles["items"]).select { |item| item["type"] == "remote" }.map do |item|
        { "current" => item["uid"] == current, "name" => item["name"], "uid" => item["uid"] }
      end
    end

    def status
      data = profiles
      config = @client.request("GET", "/configs")
      {
        "running" => true,
        "profile" => ClashVerge.profile_name(data, data["current"]),
        "profile_uid" => data["current"],
        "mode" => config["mode"],
        "tun" => config.dig("tun", "enable"),
        "ipv6" => config["ipv6"]
      }
    end

    def switch_profile(name, apply: false)
      data = profiles
      target = ClashVerge.find_profile(data, name)
      current_name = ClashVerge.profile_name(data, data["current"])
      return { "changed" => false, "from" => current_name, "to" => name } if target["uid"] == data["current"]
      return { "changed" => true, "dry_run" => true, "from" => current_name, "to" => name } unless apply

      original = File.binread(profiles_path)
      backup_path = ClashVerge.backup(profiles_path)
      quit_app
      ClashVerge.write_current_profile(profiles_path, target.fetch("uid"))
      launch_app
      wait_until(30) { status["profile"] == name }
      { "changed" => true, "from" => current_name, "to" => name, "backup" => backup_path }
    rescue StandardError
      quit_app rescue nil
      ClashVerge.atomic_write(profiles_path, original) if original
      launch_app rescue nil
      raise
    end

    def groups
      @client.proxies.map do |name, item|
        next unless item["all"].is_a?(Array)
        { "name" => name, "type" => item["type"], "now" => item["now"], "nodes" => item["all"] }
      end.compact.sort_by { |item| item["name"] }
    end

    def select_node(group, node, apply: false)
      item = groups.find { |candidate| candidate["name"] == group }
      raise ArgumentError, "未找到代理组：#{group}" unless item
      raise ArgumentError, "节点不属于代理组 #{group}：#{node}" unless item["nodes"].include?(node)
      return { "dry_run" => true, "group" => group, "from" => item["now"], "to" => node } unless apply
      { "group" => group, "now" => @client.select(group, node) }
    end

    def speedtest(name, url:, timeout:)
      uri = URI.parse(url)
      raise ArgumentError, "测速 URL 必须使用 http 或 https" unless %w[http https].include?(uri.scheme) && uri.host
      result = @client.delay(name, url: url, timeout: timeout)
      { "name" => name, "url" => url, "delay_ms" => result.fetch("delay") }
    rescue URI::InvalidURIError
      raise ArgumentError, "无效测速 URL"
    end

    def check_rule(domain)
      normalized = ClashVerge.normalize_domain(domain)
      rules = @client.request("GET", "/rules").fetch("rules")
      rules.select { |rule| rule["payload"] == normalized || rule["payload"]&.end_with?(".#{normalized}") }
    end

    def update_rule(domain, policy: nil, exact: false, remove: false, apply: false)
      normalized = ClashVerge.normalize_domain(domain)
      rule = ClashVerge.build_rule(normalized, policy, exact: exact) unless remove
      scripts = script_paths
      raise "未发现订阅绑定脚本" if scripts.empty?
      previews = scripts.to_h do |path|
        source = File.binread(path)
        rules = ClashVerge.managed_rules(source).reject { |item| item.split(",", 3)[1] == normalized }
        rules << rule unless remove
        [path, ClashVerge.replace_managed_rules(source, rules)]
      end
      return { "dry_run" => true, "domain" => normalized, "rule" => rule, "scripts" => scripts } unless apply

      originals = previews.keys.to_h { |path| [path, File.binread(path)] }
      runtime_originals = [runtime_path, @check_path].select { |path| File.exist?(path) }.to_h { |path| [path, File.binread(path)] }
      backups = originals.keys.to_h { |path| [path, ClashVerge.backup(path)] }
      previews.each { |path, content| ClashVerge.atomic_write(path, content) }
      validate_scripts(scripts)
      runtime_originals.each_key { |path| update_runtime_yaml(path, normalized, rule, remove: remove) }
      validate_runtime
      @client.reload(runtime_path)
      { "domain" => normalized, "rule" => rule, "removed" => remove, "backups" => backups }
    rescue StandardError
      originals&.each { |path, content| ClashVerge.atomic_write(path, content) }
      runtime_originals&.each { |path, content| ClashVerge.atomic_write(path, content) }
      @client.reload(runtime_path) rescue nil
      raise
    end

    def verify
      validate_scripts(script_paths)
      validate_runtime
      status.merge("scripts" => script_paths)
    end

    private

    def script_paths
      data = profiles
      ids = Array(data["items"]).select { |item| item["type"] == "remote" }.map { |item| item.dig("option", "script") }.compact
      ids << "Script" if File.exist?(File.join(home, "profiles", "Script.js"))
      ids.uniq.map { |uid| File.join(home, "profiles", "#{uid}.js") }.select { |path| File.exist?(path) }
    end

    def update_runtime_yaml(path, domain, rule, remove:)
      data = ClashVerge.load_yaml(path)
      effective_rule = rule&.gsub("${aiProxy}", current_ai_proxy)
      data["rules"] = ClashVerge.update_runtime_rules(data["rules"], domain, effective_rule, remove: remove)
      ClashVerge.atomic_write(path, YAML.dump(data))
    end

    def current_ai_proxy
      names = groups.map { |item| item["name"] }
      ["CroLAX", "🔥ChatGPT", "狗狗加速.com", "🚀 节点选择", "节点选择", "PROXY", "Proxy", "♻️自动选择"].find { |name| names.include?(name) } || names.first || "DIRECT"
    end

    def validate_scripts(paths)
      paths.each do |path|
        _out, err, status = Open3.capture3("node", "--check", path)
        raise "脚本校验失败 #{path}: #{err.strip}" unless status.success?
      end
    end

    def validate_runtime
      binary = "/Applications/Clash Verge.app/Contents/MacOS/verge-mihomo"
      _out, err, status = Open3.capture3(binary, "-t", "-d", home, "-f", runtime_path)
      raise "mihomo 配置校验失败：#{err.strip}" unless status.success?
    end

    def quit_app
      system("osascript", "-e", "tell application \"#{APP_NAME}\" to quit")
      wait_until(15) { !system("pgrep", "-x", "clash-verge", out: File::NULL, err: File::NULL) }
    end

    def launch_app
      raise "无法启动 #{APP_NAME}" unless system("open", "-a", APP_NAME)
      wait_until(30) { File.socket?(ENV.fetch("CLASH_VERGE_SOCKET", DEFAULT_SOCKET)) }
    end

    def wait_until(timeout)
      deadline = Process.clock_gettime(Process::CLOCK_MONOTONIC) + timeout
      loop do
        return true if yield
        raise "等待操作完成超时（#{timeout} 秒）" if Process.clock_gettime(Process::CLOCK_MONOTONIC) >= deadline
        sleep 0.5
      end
    end
  end
end
