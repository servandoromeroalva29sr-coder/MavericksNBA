with open('final_out.txt', 'r', encoding='utf-8') as f:
    content = f.read()
with open('print_out.txt', 'w', encoding='utf-8') as f:
    f.write(content)