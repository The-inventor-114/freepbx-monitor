<?php
declare(strict_types=1);

namespace FreepbxMonitor;

// This FreePBX 17 schema boundary deliberately never selects authentication fields.
const QUERIES = [
    'engines' => "SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN ('users','devices','trunks','pjsip','iax') LIMIT 6",
    'users' => 'SELECT extension, name FROM users ORDER BY extension LIMIT 2001',
    'devices' => 'SELECT id, tech, user, devicetype, dial FROM devices ORDER BY id LIMIT 40001',
    'trunks' => 'SELECT trunkid, name, tech, channelid, disabled FROM trunks ORDER BY trunkid LIMIT 201',
    'pjsip' => "SELECT p.id, p.keyword, p.data FROM pjsip p JOIN trunks t ON p.id = t.trunkid WHERE t.tech = 'pjsip' AND p.keyword IN ('trunk_name','registration') ORDER BY p.id, p.keyword LIMIT 401",
    'iax' => "SELECT id FROM iax WHERE id LIKE 'tr-reg-%' ORDER BY id LIMIT 201",
];

function label(mixed $value): string
{
    if (!is_string($value) && !is_int($value)) {
        throw new \RuntimeException('inventory_shape');
    }
    $value = (string)$value;
    if (!preg_match('/^.{1,100}$/usD', $value) || preg_match('/[\x00-\x1f\x7f]/', $value)) {
        throw new \RuntimeException('inventory_label');
    }
    return $value;
}

function build_inventory(array $users, array $devices, array $trunks, array $pjsip, array $iax): array
{
    $extensions = [];
    foreach ($users as $row) {
        $id = label($row['extension'] ?? null);
        if (isset($extensions[$id])) {
            throw new \RuntimeException('duplicate_extension');
        }
        $extensions[$id] = ['id' => $id, 'name' => label(($row['name'] ?? '') === '' ? $id : $row['name']),
                            'devices' => [], 'hint_context' => 'ext-local'];
    }
    $unmapped = 0;
    $deviceIds = [];
    foreach ($devices as $row) {
        $id = label($row['id'] ?? null);
        if (isset($deviceIds[$id])) {
            throw new \RuntimeException('duplicate_device');
        }
        $deviceIds[$id] = true;
        $tech = ['pjsip' => 'PJSIP', 'iax' => 'IAX2', 'iax2' => 'IAX2'][$row['tech'] ?? ''] ?? null;
        $owner = (string)($row['user'] ?? '');
        $dial = $row['dial'] ?? '';
        if (($row['devicetype'] ?? '') !== 'fixed' || !isset($extensions[$owner]) || !$tech ||
            !is_string($dial) || !preg_match('~^(PJSIP|IAX2)/([^/&]+)$~D', $dial, $match) || $match[1] !== $tech) {
            $unmapped++;
            continue;
        }
        $extensions[$owner]['devices'][] = ['technology' => $tech, 'endpoint' => label($match[2])];
        if (count($extensions[$owner]['devices']) > 20) {
            throw new \RuntimeException('device_limit');
        }
    }
    $settings = [];
    foreach ($pjsip as $row) {
        $id = label($row['id'] ?? null);
        $key = $row['keyword'] ?? '';
        if (!in_array($key, ['trunk_name', 'registration'], true) || isset($settings[$id][$key])) {
            throw new \RuntimeException('invalid_trunk_setting');
        }
        $settings[$id][$key] = label($row['data'] ?? null);
    }
    $registrations = [];
    foreach ($iax as $row) {
        $id = $row['id'] ?? '';
        if (!is_string($id) || !preg_match('/^tr-reg-([1-9][0-9]*)$/D', $id, $match)) {
            throw new \RuntimeException('invalid_iax_identity');
        }
        $registrations[$match[1]] = true;
    }
    $result = [];
    foreach ($trunks as $row) {
        $id = label($row['trunkid'] ?? null);
        if (!preg_match('/^[1-9][0-9]*$/D', $id) || isset($result[$id])) {
            throw new \RuntimeException('invalid_trunk_identity');
        }
        $tech = ['pjsip' => 'PJSIP', 'iax' => 'IAX2', 'iax2' => 'IAX2'][$row['tech'] ?? ''] ?? null;
        if (!$tech || !in_array($row['disabled'] ?? '', ['on', 'off'], true)) {
            throw new \RuntimeException('unsupported_trunk_profile');
        }
        $endpoint = $tech === 'PJSIP' ? label($settings[$id]['trunk_name'] ?? null) : label($row['channelid'] ?? null);
        $mode = $settings[$id]['registration'] ?? null;
        if ($tech === 'PJSIP' && !in_array($mode, [null, 'none', 'send', 'receive'], true)) {
            throw new \RuntimeException('invalid_registration_mode');
        }
        $required = $tech === 'IAX2' ? isset($registrations[$id]) : match ($mode) {
            'send' => true, 'none' => false, default => null,
        };
        $result[$id] = ['id' => 'trunk-'.$id, 'name' => label(($row['name'] ?? '') === '' ? $endpoint : $row['name']),
                        'technology' => $tech, 'endpoint' => $endpoint, 'disabled' => $row['disabled'] === 'on',
                        'registration_required' => $required,
                        'registration_id' => $tech === 'PJSIP' && $required === true ? $endpoint : null];
    }
    return ['inventory' => ['extensions' => array_values($extensions), 'trunks' => array_values($result)],
            'unmapped_devices' => $unmapped];
}

function read_inventory(object $database): array
{
    $observed = microtime(true);
    if ($database->inTransaction()) {
        throw new \RuntimeException('existing_transaction');
    }
    if ($database->exec('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ') === false ||
        $database->exec('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY') === false) {
        throw new \RuntimeException('readonly_transaction_failed');
    }
    try {
        $rows = [];
        $limits = ['engines' => 5, 'users' => 2000, 'devices' => 40000, 'trunks' => 200, 'pjsip' => 400, 'iax' => 200];
        foreach (QUERIES as $name => $query) {
            $statement = $database->prepare($query);
            if (!$statement || !$statement->execute()) {
                throw new \RuntimeException('metadata_query_failed');
            }
            $values = $statement->fetchAll(\PDO::FETCH_ASSOC);
            if ($statement->errorCode() !== '00000' || !is_array($values) || count($values) > $limits[$name]) {
                throw new \RuntimeException('metadata_query_failed');
            }
            $rows[$name] = $values;
            if ($name === 'engines') {
                $engines = array_column($values, 'ENGINE', 'TABLE_NAME');
                foreach (['users', 'devices', 'trunks', 'pjsip', 'iax'] as $table) {
                    if (($engines[$table] ?? '') !== 'InnoDB') {
                        throw new \RuntimeException('unsupported_table_engine');
                    }
                }
            }
        }
        $result = build_inventory($rows['users'], $rows['devices'], $rows['trunks'], $rows['pjsip'], $rows['iax']);
        return ['schema_version' => '1', 'source' => 'freepbx', 'complete' => true,
                'observed_at' => $observed, ...$result];
    } finally {
        if ($database->exec('ROLLBACK') === false) {
            throw new \RuntimeException('rollback_failed');
        }
    }
}
