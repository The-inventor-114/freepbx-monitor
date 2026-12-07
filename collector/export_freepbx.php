<?php
declare(strict_types=1);

// Bootstrap output/errors can contain credentials; this process is a private JSON pipe.
ini_set('display_errors', '0');
ini_set('log_errors', '0');
ob_start(static fn(string $content): string => '');
try {
    if (PHP_SAPI !== 'cli' || PHP_VERSION_ID < 80200) {
        throw new RuntimeException('unsupported_runtime');
    }
    require __DIR__.'/freepbx_inventory.php';
    require '/etc/freepbx.conf';
    $document = \FreepbxMonitor\read_inventory(\FreePBX::Database());
    $json = json_encode($document, JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE);
    if (strlen($json) > 1024 * 1024) {
        throw new RuntimeException('document_size');
    }
    while (ob_get_level() > 0) {
        ob_end_clean();
    }
    echo $json, "\n";
} catch (Throwable $error) {
    while (ob_get_level() > 0) {
        ob_end_clean();
    }
    fwrite(STDERR, "inventory_export_failed\n");
    exit(1);
}
