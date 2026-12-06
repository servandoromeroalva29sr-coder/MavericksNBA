for i in range(2):
    with open('exp_' + str(i) + '.txt', 'r', encoding='utf-8') as f:
        content = f.read()
    with open('out_' + str(i) + '.txt', 'w', encoding='utf-8') as f:
        f.write('Pick ' + str(i) + ': ' + content + '\n')
print('Done')