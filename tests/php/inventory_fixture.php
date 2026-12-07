<?php
declare(strict_types=1);
require __DIR__.'/../../collector/freepbx_inventory.php';

class FakeDatabase
{
    public bool $active = false;
    public array $commands = [];
    public function __construct(public array $rows, public string $mode) {}
    public function inTransaction(): bool { return $this->active; }
    public function exec(string $sql): int
    {
        $allowed = ['SET TRANSACTION ISOLATION LEVEL REPEATABLE READ',
                    'START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY', 'ROLLBACK'];
        if (!in_array($sql, $allowed, true)) { throw new RuntimeException('unexpected_write'); }
        $this->commands[] = $sql;
        if (str_starts_with($sql, 'START')) { $this->active = true; }
        if ($sql === 'ROLLBACK') { $this->active = false; }
        return 0;
    }
    public function prepare(string $sql): object
    {
        if (!$this->active) { throw new RuntimeException('transaction_required'); }
        $name = array_search($sql, \FreepbxMonitor\QUERIES, true);
        if ($name === false) { throw new RuntimeException('unexpected_query'); }
        if ($this->mode === 'query_fail' && $name === 'devices') {
            throw new RuntimeException('private-db-error');
        }
        if ($name === 'engines') {
            $values = [];
            foreach (['users', 'devices', 'trunks', 'pjsip', 'iax'] as $table) {
                $values[] = ['TABLE_NAME' => $table, 'ENGINE' => $this->mode === 'nontransactional' ? 'MyISAM' : 'InnoDB'];
            }
            if ($this->mode === 'missing_table') { array_pop($values); }
        } else { $values = $this->rows[$name]; }
        if ($this->mode === 'bad_flag' && $name === 'trunks') { $values[0]['disabled'] = 'maybe'; }
        return new class($values) {
            public function __construct(private array $values) {}
            public function execute(): bool { return true; }
            public function fetchAll(int $mode): array { return $this->values; }
            public function errorCode(): string { return '00000'; }
        };
    }
}

$db = new FakeDatabase(json_decode(stream_get_contents(STDIN), true, 512, JSON_THROW_ON_ERROR), $argv[1] ?? 'normal');
try {
    $document = \FreepbxMonitor\read_inventory($db);
    if ($db->active || end($db->commands) !== 'ROLLBACK') { throw new RuntimeException('transaction_left_open'); }
    echo json_encode($document, JSON_THROW_ON_ERROR), "\n";
} catch (Throwable $error) {
    if ($db->active) { fwrite(STDERR, "transaction_left_open\n"); exit(2); }
    fwrite(STDERR, "fixture_export_failed\n");
    exit(1);
}
